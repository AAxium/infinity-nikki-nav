"""只查询 Windows 令牌，不改变进程权限或发送输入。"""
import os


def integrity_level(pid):
    import win32api
    import win32security

    try:
        process = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        try:
            token = win32security.OpenProcessToken(process, 8)  # TOKEN_QUERY
            try:
                sid, _ = win32security.GetTokenInformation(token, 25)  # TokenIntegrityLevel
                return sid.GetSubAuthority(sid.GetSubAuthorityCount() - 1)
            finally:
                token.Close()
        finally:
            process.Close()
    except win32api.error as exc:
        raise OSError(str(exc)) from exc


def require_input_access(pid):
    try:
        source = integrity_level(os.getpid())
        target = integrity_level(pid)
    except (ImportError, OSError, RuntimeError) as exc:
        raise RuntimeError(f'无法核对游戏输入权限，已停止：{exc}') from exc
    levels = f'Python {source}，游戏 {target}'
    if source < target:
        raise PermissionError(f'输入权限不足（{levels}），请确认两个进程的权限等级一致后重试')
    return levels
