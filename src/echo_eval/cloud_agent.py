"""Outbound Windows/Linux executor for the single-site cloud control plane."""
from __future__ import annotations

import argparse
import errno
import hashlib
import ipaddress
import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit

from echo_eval.cloud_env_check import inspect_agent_environment
from echo_eval.cloud_model_proxy import local_model_proxy
from echo_eval.cloud_transport import WebSocketRpc, agent_origin
from echo_eval.config import REPO_ROOT, apply_runtime_overrides, export_config_dict, load_config
from echo_eval.desktop_session import SESSION_ENV, check_stop, publish_status, wait_for_change
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.app_cleanup import cleanup_interrupted_job
from echo_eval.windows_paths import extend_windows_tool_path

TERMINAL = {"passed", "failed", "error", "skipped"}
MAX_EVIDENCE_BYTES = 256 * 1024 * 1024
HEARTBEAT_INTERVAL = 20
TOP_FILES = {"capture.mp4", "case.json", "precondition.json", "timeline.json", "run_meta.json",
             "evaluation.json", "report.md", "asr_summary.json", "latency_summary.json", "mos_summary.json"}
MEDIA_DIRS = {"frames", "steps", "asr_frames", "latency_frames", "mos_audio", "wake_check", "post_speech_frames"}


def read_json(file: Path) -> dict:
    try:
        return json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_json(file: Path, data: dict) -> None:
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(file)


class CloudClient:
    endpoint = "/api/agent"

    def __init__(self, origin: str, agent_id: str, token: str):
        self.transport = WebSocketRpc(origin, {
            "Authorization": f"Bearer {token}", "X-Echo-Agent": agent_id,
        })

    def post(self, action: str, **payload) -> dict:
        return self.transport.request("POST", self.endpoint, body={"action": action, **payload}, timeout=10)

    def download(self, job: dict, kind: str, dest: Path | None = None, name: str = "") -> dict:
        query = urlencode({"job": job["id"], "claim": job["claimId"], "kind": kind, "name": name})
        path = f"{self.endpoint}?{query}"
        if dest is None:
            return self.transport.request("GET", path, timeout=30)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with tmp.open("wb") as target:
                self.transport.request("GET", path, target=target, timeout=30)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        return {}

    def upload(self, job: dict, case_id: str, name: str, file: Path) -> None:
        query = urlencode({"job": job["id"], "claim": job["claimId"], "case": case_id, "name": name})
        digest = hashlib.sha256()
        length = 0
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                length += len(chunk)
                digest.update(chunk)
            stream.seek(0)
            response = self.transport.request("PUT", f"{self.endpoint}?{query}", source=stream,
                                              length=length, sha256=digest.hexdigest(), timeout=30)
            if not response.get("ok"):
                raise URLError("证据上传未确认")

    def model(self, job: dict, body: dict) -> dict:
        job_id = quote(job["id"], safe="")
        claim_id = quote(job["claimId"], safe="")
        path = f"{self.endpoint}/model/{job_id}/{claim_id}/chat/completions"
        return self.transport.request("POST", path, body=body, timeout=145)

    def state(self) -> tuple[int, dict]:
        return self.transport.state()

    def wait_state(self, revision: int, timeout: float) -> None:
        self.transport.wait_state(revision, timeout)

    def close(self) -> None:
        self.transport.close()


def sync_assets(client: CloudClient, job: dict, kind: str, root: Path) -> None:
    for name in client.download(job, kind).get("files", []):
        rel = PurePosixPath(name)
        dest = root.joinpath(*rel.parts)
        if rel.is_absolute() or ".." in rel.parts or not dest.resolve().is_relative_to(root.resolve()):
            raise ValueError("云端素材路径无效")
        client.download(job, kind, dest, name)


def stopped_process(worker: subprocess.Popen) -> None:
    if worker.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(worker.pid), "/T", "/F"], capture_output=True, timeout=10)
    else:
        os.killpg(worker.pid, signal.SIGTERM)
    try:
        worker.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            raise RuntimeError("现场进程尚未停止，任务保留领用状态")
        os.killpg(worker.pid, signal.SIGKILL)
        worker.wait(timeout=5)


def cleanup_case_apps(folder: Path) -> None:
    journal = folder / "case-apps.json"
    if journal.exists():
        try:
            cleanup_interrupted_job(str(folder / "device.json"), str(journal))
        except (AdbError, OSError, ValueError) as error:
            print(f"现场应用清理失败：{error}", flush=True)


def worker_error(log: Path) -> str | None:
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 16_384))
        lines = stream.read().decode("utf-8", errors="replace").splitlines()
    return next((detail.strip() for heading, detail in zip(lines, lines[1:]) if heading == "run: FAIL"), None)


def case_rows(client: CloudClient, job: dict, folder: Path, progress: dict, done: set[str]) -> list[dict]:
    results = []
    for row in progress.get("cases", []):
        case_id = row["case_id"]
        if case_id in done or row.get("status") not in TERMINAL:
            continue
        result = {key: row[key] for key in ("case_id", "name", "error", "started_at", "finished_at", "path_labels") if key in row}
        oversized = []
        run_dir = Path(row["run_dir"]).resolve() if row.get("run_dir") else None
        if run_dir and run_dir.is_dir() and run_dir.is_relative_to((folder / "captures").resolve()):
            for file in run_dir.rglob("*"):
                if not file.is_file() or file.is_symlink():
                    continue
                rel = file.relative_to(run_dir)
                if rel.as_posix() in TOP_FILES or (
                    len(rel.parts) == 2 and rel.parts[0] in MEDIA_DIRS and file.suffix.lower() in {".jpg", ".jpeg", ".png", ".wav"}
                ):
                    if file.stat().st_size > MAX_EVIDENCE_BYTES:
                        oversized.append(rel.as_posix())
                    else:
                        client.upload(job, case_id, rel.as_posix(), file)
        if oversized:
            result["evidence_warning"] = f"以下证据超过上传上限，已保存在现场：{', '.join(oversized)}"
        status = row["status"]
        result["passed"] = status == "passed" if status in {"passed", "failed"} else None
        results.append(result)
    return results


def notify(client: CloudClient, action: str, job: dict, **fields) -> dict:
    return client.post(action, id=job["id"], claimId=job["claimId"], **fields)


def terminal_cloud_error(error: Exception) -> bool:
    return isinstance(error, HTTPError) and (error.code in (401, 403) or
                                             (error.code == 409 and not error.url.endswith("/ws/agent")))


def start_worker(client: CloudClient, job: dict, folder: Path, config_path: Path, marker: Path,
                 relay: tuple[str, str] | None = None) -> subprocess.Popen:
    extension = job["extension"]
    if extension not in (".csv", ".xlsx", ".xlsm", ".txt"):
        raise ValueError("评测集格式无效")
    dataset = folder / f"dataset{extension}"
    client.download(job, "dataset", dataset)
    cfg = apply_runtime_overrides(load_config(config_path), job.get("params") or {})
    cfg.capture.local_dir = str(folder / "captures")
    cfg.precondition.cache_dir = str(REPO_ROOT / "artifacts" / "precondition_cache")
    if not cfg.run.use_text_interface:
        sync_assets(client, job, "tts", folder / "tts")
        if cfg.run.wake_enabled:
            sync_assets(client, job, "wake", folder / "wake")
    cfg.tts.library_dir = str(folder / "tts")
    device = folder / "device.json"
    write_json(device, export_config_dict(cfg))
    env = {**os.environ, "ECHO_EVAL_PROGRESS_FILE": str(folder / "progress.json"),
           "ECHO_EVAL_PAUSE_FILE": str(folder / "pause"), "ECHO_EVAL_WAKE_DIR": str(folder / "wake"),
           "ECHO_EVAL_APP_CLEANUP_FILE": str(folder / "case-apps.json"),
           "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONPATH": str(REPO_ROOT / "src"), "PYTHONUNBUFFERED": "1"}
    if job["backend"] == "vl":
        if relay is None:
            raise RuntimeError("现场模型转发未启动")
        endpoint, token = relay
        model = folder / "relay-model.json"
        write_json(model, {"models": {"vl_eval": {
            "base_url": endpoint, "api_key": token, "model_id": "vl_eval", "timeout": 180, "max_retries": 1,
        }}})
        env["VL_EVAL_CONFIG"] = str(model)
        no_proxy = ",".join(filter(None, (env.get("no_proxy"), env.get("NO_PROXY"), "localhost", "127.0.0.1")))
        env["no_proxy"] = env["NO_PROXY"] = no_proxy
    log_path = folder / "run.log"
    args = [sys.executable, "--internal-worker", str(log_path)] if getattr(sys, "frozen", False) else [
        sys.executable, "-B", "-m", "echo_eval",
    ]
    args.extend(["run", "--config", str(device), "--excel", str(dataset), "--backend", job["backend"]])
    if case_ids := job.get("caseIds"):
        selection = folder / "case-ids.json"
        selection.write_text(json.dumps(case_ids, ensure_ascii=False), encoding="utf-8")
        args.extend(["--case-ids-file", str(selection)])
    elif job.get("caseId"):
        args.extend(["--case-id", job["caseId"]])
    command = notify(client, "progress", job).get("command")
    if command == "stop":
        raise InterruptedError("开测前已请求停止")
    if command == "pause":
        (folder / "pause").touch()
    check_stop()
    write_json(marker, {"job": job, "state": "executing"})
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    if os.name == "nt" and os.environ.get(SESSION_ENV):
        flags |= subprocess.CREATE_NO_WINDOW
    with log_path.open("ab") as log:
        return subprocess.Popen(args, cwd=REPO_ROOT, env=env, stdout=log, stderr=log,
                                start_new_session=os.name != "nt",
                                creationflags=flags)


def upload_results(client: CloudClient, job: dict, folder: Path, progress: dict, uploaded: set[str]) -> set[str]:
    rows = case_rows(client, job, folder, progress, uploaded)
    if rows:
        notify(client, "progress", job, results=rows)
    return {row["case_id"] for row in rows}


def monitor_worker(client: CloudClient, job: dict, folder: Path, worker: subprocess.Popen,
                   uploaded: set[str]) -> bool:
    pause_file = folder / "pause"
    last_progress = float("-inf")
    next_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL
    pending_upload = None
    stopped = False
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="cloud-evidence") as uploads:
        try:
            while worker.poll() is None:
                check_stop()
                revision, state = client.state()
                command = state.get("command") if state.get("jobId") == job["id"] else None
                if command == "pause" or not state:
                    pause_file.touch()
                try:
                    if command != "stop" and time.monotonic() - last_progress >= 2:
                        last_progress = time.monotonic()
                        progress = read_json(folder / "progress.json")
                        response = notify(client, "progress", job, progress=progress)
                        # Use the newest server state when a control event arrived during the RPC.
                        latest_revision, latest = client.state()
                        command = (latest.get("command") if latest_revision != revision and
                                   latest.get("jobId") == job["id"] else response.get("command"))
                        state = latest
                        if pending_upload is not None and pending_upload.done():
                            finished_upload, pending_upload = pending_upload, None
                            uploaded.update(finished_upload.result())
                        if command != "stop" and pending_upload is None and any(
                            row.get("status") in TERMINAL and row["case_id"] not in uploaded
                            for row in progress.get("cases", [])
                        ):
                            pending_upload = uploads.submit(upload_results, client, job, folder, progress, uploaded.copy())
                    if command == "stop":
                        stopped_process(worker)
                        cleanup_case_apps(folder)
                        stopped = True
                        break
                    if time.monotonic() >= next_heartbeat:
                        next_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL
                        ok, detail, s50_ip = check_device_status(folder / "device.json", reconnect=False)
                        report_device(client, "heartbeat", ok, detail, s50_ip)
                        publish_status("running", "执行任务中。" if ok else detail,
                                       cloud_connected=True, device_ok=ok)
                    if command != "pause" and state:
                        pause_file.unlink(missing_ok=True)
                    elif command == "pause":
                        pause_file.touch()
                except (URLError, TimeoutError) as error:
                    if terminal_cloud_error(error):
                        raise
                    pause_file.touch()
                    print(f"进度或证据暂未上传，下次重试：{error}", flush=True)
                wait_for_change(client, revision, max(0.0, last_progress + 2 - time.monotonic()))
        except BaseException:
            stopped_process(worker)
            cleanup_case_apps(folder)
            raise
        if pending_upload is not None:
            try:
                uploaded.update(pending_upload.result())
            except (URLError, TimeoutError) as error:
                print(f"证据暂未上传，结束时重试：{error}", flush=True)
    return stopped


def run_claim(client: CloudClient, assignment: dict, marker: Path, config: Path, *, recover: bool) -> None:
    job = assignment["job"]
    folder = marker.parent / job["id"] / str(job["attempt"])
    if not folder.resolve().is_relative_to(marker.parent.resolve()):
        raise ValueError("任务路径无效")
    folder.mkdir(parents=True, exist_ok=True)
    if assignment["state"] == "executing":
        if not recover:
            raise RuntimeError("上次现场执行中断。确认原执行器和子进程已退出后，使用 --recover-interrupted 上报中断结果。")
        cleanup_case_apps(folder)
        assignment.update(state="finished", stopped=True, exitCode=2, error="现场执行器中断，保留已完成用例")
        write_json(marker, assignment)
        (folder / "relay-model.json").unlink(missing_ok=True)
    uploaded = set(assignment.get("uploadedCases", []))
    interrupted = False
    if assignment["state"] == "claimed":
        worker = None
        try:
            relay_context = local_model_proxy(client, job) if job.get("backend") == "vl" else nullcontext()
            with relay_context as relay:
                worker = start_worker(client, job, folder, config, marker, relay)
                stopped = monitor_worker(client, job, folder, worker, uploaded)
            error = worker_error(folder / "run.log") if not stopped and worker.returncode not in (0, 1) else None
            if not stopped and worker.returncode not in (0, 1):
                cleanup_case_apps(folder)
            assignment.update(state="finished", stopped=stopped, exitCode=worker.returncode, error=error)
        except InterruptedError as error:
            assignment.update(state="finished", stopped=True, exitCode=2, error=str(error))
        except (URLError, TimeoutError):
            raise
        except (Exception, KeyboardInterrupt) as error:
            if worker is not None and worker.poll() is None:
                stopped_process(worker)
                cleanup_case_apps(folder)
            interrupted = isinstance(error, KeyboardInterrupt)
            assignment.update(state="finished", stopped=interrupted, exitCode=2,
                              error="现场执行端已退出" if interrupted else str(error))
        finally:
            if assignment["state"] == "finished":
                assignment["uploadedCases"] = sorted(uploaded)
                write_json(marker, assignment)
            (folder / "relay-model.json").unlink(missing_ok=True)
    try:
        progress = read_json(folder / "progress.json")
        last_uploaded = upload_results(client, job, folder, progress, uploaded)
        if last_uploaded:
            uploaded.update(last_uploaded)
            assignment["uploadedCases"] = sorted(uploaded)
            write_json(marker, assignment)
        notify(client, "finish", job, progress=progress, exitCode=assignment.get("exitCode", 2),
               stopped=assignment.get("stopped", False), error=assignment.get("error"))
        marker.unlink(missing_ok=True)
    finally:
        if interrupted:
            raise KeyboardInterrupt


def _adb_endpoint_ip(serial: str) -> str | None:
    try:
        endpoint = urlsplit(f"//{serial}")
        if not endpoint.hostname or not endpoint.port or endpoint.username is not None or (
            endpoint.path or endpoint.query or endpoint.fragment
        ):
            return None
        ip = ipaddress.ip_address(endpoint.hostname)
    except ValueError:
        return None
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast:
        return None
    return str(ip).partition("%")[0]


def check_device_status(config: Path, *, reconnect: bool = True) -> tuple[bool, str, str | None]:
    try:
        settings = load_config(config).adb
        adb = AdbClient(settings.resolved_serial, adb_path=settings.adb_path)
        if reconnect:
            state = adb.device_state()
            if not state or not state.ok:
                state = adb.connect(timeout_sec=settings.connect_timeout_sec)
            serial = state.serial if state and state.ok else None
        else:
            result = adb.run(["-s", adb.serial, "get-state"], check=False, timeout=3)
            serial = adb.serial if result.returncode == 0 and result.stdout.strip() == "device" else None
    except (AdbError, OSError, ValueError) as error:
        print(f"[echo-eval][adb] 检查失败：{error}", flush=True)
        return False, f"现场设备不可用 ({type(error).__name__})", None
    if not serial:
        return False, "S50 ADB 未连接", None
    return True, "现场 S50 ADB 检查完成", _adb_endpoint_ip(serial)


def check_device(config: Path) -> tuple[bool, str]:
    ok, detail, _ = check_device_status(config)
    return ok, detail


def report_device(client: CloudClient, action: str, ok: bool, detail: str, s50_ip: str | None) -> dict:
    return client.post(action, deviceOk=ok, detail=detail, s50Ip=s50_ip if ok else None, envCheckSupported=True)


def run_environment_check(client: CloudClient, config: Path, check_id: str) -> tuple[bool, str] | None:
    if not client.post("env-check-claim", checkId=check_id).get("ok"):
        return None
    try:
        report = inspect_agent_environment(config)
    except Exception as error:
        print(f"[echo-eval][env-check] 现场检查异常 ({type(error).__name__})", flush=True)
        client.post("env-check-finish", checkId=check_id, items=[], error="现场 Agent 无法完成环境检查。")
        return None

    client.post("env-check-finish", checkId=check_id, items=report.items)
    ok = report.ready_serial is not None
    detail = "现场 S50 ADB 检查完成" if ok else "S50 ADB 未连接，请查看环境检查结果。"
    report_device(client, "heartbeat", ok, detail, _adb_endpoint_ip(report.ready_serial) if report.ready_serial else None)
    return ok, detail


def main() -> None:
    parser = argparse.ArgumentParser(description="Echo Eval 现场执行 Agent")
    parser.add_argument("--cloud", default=os.environ.get("ECHO_EVAL_CLOUD_URL", ""),
                        help="云端 WebSocket 地址，例如 ws://服务器IP:8780")
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs" / "device.yaml")
    parser.add_argument("--work", type=Path, default=REPO_ROOT / "artifacts" / "agent")
    parser.add_argument("--recover-interrupted", action="store_true")
    args = parser.parse_args()
    try:
        origin = agent_origin(args.cloud)
    except ValueError as error:
        parser.error(str(error))
    token = os.environ.get("ECHO_EVAL_AGENT_TOKEN", "")
    if len(token) < 32:
        parser.error("ECHO_EVAL_AGENT_TOKEN 至少 32 字符")
    extend_windows_tool_path()
    client = CloudClient(origin, os.environ.get("ECHO_EVAL_AGENT_ID", "s50-site"), token)
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    marker = work / "active.json"
    # Exclusive local process lock, automatically released on process exit.
    with closing(client), (work / "agent.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            message = "此工作目录已有现场 Agent 在运行。请先停止原 Agent，再启动。"
            publish_status("error", message)
            raise SystemExit(message) from None
        publish_status("connecting", "正在检查 S50 并连接云端。")
        recover_remote = args.recover_interrupted and not marker.exists()
        next_heartbeat = 0.0
        last_env_check = None
        ok = False
        while True:
            try:
                check_stop()
                if recover_remote:
                    job = client.post("recover").get("job")
                    if job:
                        write_json(marker, {"job": job, "state": "executing"})
                    recover_remote = False
                assignment = read_json(marker)
                if not assignment:
                    revision, state = client.state()
                    check_id = state.get("envCheckId")
                    if isinstance(check_id, str) and check_id and check_id != last_env_check:
                        last_env_check = check_id
                        health = run_environment_check(client, args.config, check_id)
                        if health is not None:
                            ok, detail = health
                            next_heartbeat = time.monotonic() + (HEARTBEAT_INTERVAL if ok else 3)
                            publish_status("running", "已连接云端，等待任务。" if ok else detail,
                                           cloud_connected=True, device_ok=ok)
                        continue
                    heartbeat_due = not state or time.monotonic() >= next_heartbeat
                    job = None
                    if heartbeat_due or state.get("ready"):
                        ok, detail, s50_ip = check_device_status(args.config)
                        if heartbeat_due or not ok:
                            report_device(client, "heartbeat", ok, detail, s50_ip)
                            revision, state = client.state()
                            check_id = state.get("envCheckId")
                            if isinstance(check_id, str) and check_id and check_id != last_env_check:
                                continue
                        publish_status("running", "已连接云端，等待任务。" if ok else detail,
                                       cloud_connected=True, device_ok=ok)
                        next_heartbeat = time.monotonic() + (HEARTBEAT_INTERVAL if ok else 3)
                        if ok and state.get("ready"):
                            job = report_device(client, "claim", ok, detail, s50_ip).get("job")
                    if not job:
                        wait_for_change(client, revision, max(0, next_heartbeat - time.monotonic()))
                        continue
                    assignment = {"job": job, "state": "claimed"}
                    write_json(marker, assignment)
                run_claim(client, assignment, marker, args.config, recover=args.recover_interrupted)
                next_heartbeat = 0.0
            except KeyboardInterrupt:
                return
            except (URLError, TimeoutError) as error:
                if terminal_cloud_error(error):
                    message = f"云端拒绝请求（{error.code}），请核对认证或任务领用状态"
                    publish_status("error", message, device_ok=ok)
                    raise SystemExit(message) from error
                if isinstance(error, HTTPError) and error.code == 409:
                    print("同一 ID 的 Agent 已在线，等待原连接断开。", flush=True)
                else:
                    print(f"云端暂不可用，保留现场进度并重试 ({type(error).__name__})", flush=True)
                publish_status("connecting", "等待原连接断开。" if isinstance(error, HTTPError) and error.code == 409
                               else "云端暂不可用，正在重试。", device_ok=ok)
                time.sleep(3)


if __name__ == "__main__":
    main()
