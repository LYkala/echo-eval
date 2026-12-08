"""Keep Windows field workers and their descendants inside the Agent's lifetime."""
import os


def bind_windows_children():
    if os.name != "nt":
        return None
    import ctypes as ct
    from ctypes import wintypes as wt

    class BasicLimits(ct.Structure):
        _fields_ = [
            ("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", wt.DWORD),
            ("min_working_set", ct.c_size_t), ("max_working_set", ct.c_size_t),
            ("active_processes", wt.DWORD), ("affinity", ct.c_size_t),
            ("priority", wt.DWORD), ("scheduling_class", wt.DWORD),
        ]

    class ExtendedLimits(ct.Structure):
        _fields_ = [("basic", BasicLimits), ("io_counters", ct.c_uint64 * 6),
                    ("memory_limits_and_peaks", ct.c_size_t * 4)]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes, create.restype = [ct.c_void_p, wt.LPCWSTR], wt.HANDLE
    configure = kernel.SetInformationJobObject
    configure.argtypes = [wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD]
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = [wt.HANDLE, wt.HANDLE]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = create(None, None)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not configure(handle, 9, ct.byref(limits), ct.sizeof(limits)) or not assign(handle, wt.HANDLE(-1)):
        error = ct.WinError(ct.get_last_error())
        kernel.CloseHandle(handle)
        raise error
    # Intentionally kept until process exit. Children inherit membership, not the handle.
    return handle
