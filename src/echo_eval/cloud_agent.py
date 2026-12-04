"""Outbound Windows/Linux executor for the single-site cloud control plane."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from echo_eval.config import REPO_ROOT, apply_runtime_overrides, export_config_dict, load_config
from echo_eval.device.adb import AdbClient, AdbError
from echo_eval.device.app_cleanup import cleanup_interrupted_job

TERMINAL = {"passed", "failed", "error", "skipped"}
MAX_EVIDENCE_BYTES = 256 * 1024 * 1024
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
    def __init__(self, origin: str, agent_id: str, token: str):
        self.origin = origin.rstrip("/")
        self.endpoint = self.origin + "/api/agent"
        self.headers = {"Authorization": f"Bearer {token}", "X-Echo-Agent": agent_id}
        self.token = token

    def post(self, action: str, **payload) -> dict:
        body = json.dumps({"action": action, **payload}, ensure_ascii=False).encode("utf-8")
        req = Request(self.endpoint, data=body, headers={**self.headers, "Content-Type": "application/json"})
        with urlopen(req, timeout=10) as response:
            return json.load(response)

    def download(self, job: dict, kind: str, dest: Path | None = None, name: str = "") -> dict:
        query = urlencode({"job": job["id"], "claim": job["claimId"], "kind": kind, "name": name})
        with urlopen(Request(f"{self.endpoint}?{query}", headers=self.headers), timeout=30) as response:
            if dest is None:
                return json.load(response)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".part")
            with tmp.open("wb") as target:
                while chunk := response.read(1024 * 1024):
                    target.write(chunk)
            tmp.replace(dest)
            return {}

    def upload(self, job: dict, case_id: str, name: str, file: Path) -> None:
        query = urlencode({"job": job["id"], "claim": job["claimId"], "case": case_id, "name": name})
        digest = hashlib.sha256()
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            stream.seek(0)
            request = Request(f"{self.endpoint}?{query}", data=stream, headers={
                **self.headers, "Content-Length": str(file.stat().st_size), "X-Content-Sha256": digest.hexdigest(),
            }, method="PUT")
            with urlopen(request, timeout=30) as response:
                if not json.load(response).get("ok"):
                    raise RuntimeError("证据上传未确认")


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


def start_worker(client: CloudClient, job: dict, folder: Path, config_path: Path, marker: Path) -> subprocess.Popen:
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
        model = folder / "relay-model.json"
        write_json(model, {"models": {"vl_eval": {
            "base_url": f"{client.origin}/api/agent/model/{job['id']}/{job['claimId']}",
            "api_key": client.token, "model_id": "vl_eval", "timeout": 180, "max_retries": 1,
        }}})
        env["VL_EVAL_CONFIG"] = str(model)
    args = [sys.executable, "-B", "-m", "echo_eval", "run", "--config", str(device),
            "--excel", str(dataset), "--backend", job["backend"]]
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
    write_json(marker, {"job": job, "state": "executing"})
    with (folder / "run.log").open("ab") as log:
        return subprocess.Popen(args, cwd=REPO_ROOT, env=env, stdout=log, stderr=log,
                                start_new_session=os.name != "nt",
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)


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
            worker = start_worker(client, job, folder, config, marker)
            stopped = False
            while worker.poll() is None:
                progress = read_json(folder / "progress.json")
                try:
                    response = notify(client, "progress", job, progress=progress)
                    command = response.get("command")
                    if command == "stop":
                        stopped_process(worker)
                        cleanup_case_apps(folder)
                        stopped = True
                        break
                    if command == "pause":
                        (folder / "pause").touch()
                    else:
                        (folder / "pause").unlink(missing_ok=True)
                    rows = case_rows(client, job, folder, progress, uploaded)
                    if rows:
                        notify(client, "progress", job, results=rows)
                        uploaded.update(row["case_id"] for row in rows)
                except (URLError, TimeoutError) as error:
                    (folder / "pause").touch()
                    print(f"进度或证据暂未上传，下次重试：{error}", flush=True)
                time.sleep(2)
            error = worker_error(folder / "run.log") if not stopped and worker.returncode not in (0, 1) else None
            if not stopped and worker.returncode not in (0, 1):
                cleanup_case_apps(folder)
            assignment.update(state="finished", stopped=stopped, exitCode=worker.returncode, error=error)
        except InterruptedError as error:
            assignment.update(state="finished", stopped=True, exitCode=2, error=str(error))
        except (URLError, TimeoutError):
            raise
        except (Exception, KeyboardInterrupt) as error:
            if worker is not None:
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
        results = case_rows(client, job, folder, progress, uploaded)
        if results:
            notify(client, "progress", job, results=results)
            uploaded.update(row["case_id"] for row in results)
            assignment["uploadedCases"] = sorted(uploaded)
            write_json(marker, assignment)
        notify(client, "finish", job, progress=progress, exitCode=assignment.get("exitCode", 2),
               stopped=assignment.get("stopped", False), error=assignment.get("error"))
        marker.unlink(missing_ok=True)
    finally:
        if interrupted:
            raise KeyboardInterrupt


def check_device(config: Path) -> tuple[bool, str]:
    try:
        settings = load_config(config).adb
        adb = AdbClient(settings.resolved_serial, adb_path=settings.adb_path)
        state = adb.device_state()
        if not state or not state.ok:
            adb.connect(timeout_sec=settings.connect_timeout_sec)
        state = adb.device_state()
        return bool(state and state.ok), "现场 S50 ADB 检查完成"
    except (AdbError, OSError, ValueError) as error:
        return False, f"现场设备不可用 ({type(error).__name__})"


def main() -> None:
    parser = argparse.ArgumentParser(description="Echo Eval 现场执行 Agent")
    parser.add_argument("--cloud", default=os.environ.get("ECHO_EVAL_CLOUD_URL", ""),
                        help="云端 HTTP 或 HTTPS 地址，例如 http://服务器IP:8780")
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs" / "device.yaml")
    parser.add_argument("--work", type=Path, default=REPO_ROOT / "artifacts" / "agent")
    parser.add_argument("--recover-interrupted", action="store_true")
    args = parser.parse_args()
    url = urlsplit(args.cloud)
    if not url.hostname or url.scheme not in {"http", "https"}:
        parser.error("--cloud 需要有效的 HTTP 或 HTTPS 地址")
    token = os.environ.get("ECHO_EVAL_AGENT_TOKEN", "")
    if len(token) < 32:
        parser.error("ECHO_EVAL_AGENT_TOKEN 至少 32 字符")
    client = CloudClient(args.cloud, os.environ.get("ECHO_EVAL_AGENT_ID", "s50-site"), token)
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    marker = work / "active.json"
    # Exclusive local process lock, automatically released on process exit.
    with (work / "agent.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.recover_interrupted and not marker.exists():
            job = client.post("recover").get("job")
            if job:
                write_json(marker, {"job": job, "state": "executing"})
        while True:
            try:
                assignment = read_json(marker)
                if not assignment:
                    ok, detail = check_device(args.config)
                    job = client.post("claim", deviceOk=ok, detail=detail).get("job")
                    if not job:
                        time.sleep(3)
                        continue
                    assignment = {"job": job, "state": "claimed"}
                    write_json(marker, assignment)
                run_claim(client, assignment, marker, args.config, recover=args.recover_interrupted)
            except KeyboardInterrupt:
                return
            except (URLError, TimeoutError) as error:
                if isinstance(error, HTTPError) and error.code in (401, 409):
                    raise SystemExit(f"云端拒绝请求（{error.code}），请核对认证或任务领用状态") from error
                print(f"云端暂不可用，保留现场进度并重试 ({type(error).__name__})", flush=True)
                time.sleep(3)


if __name__ == "__main__":
    main()
