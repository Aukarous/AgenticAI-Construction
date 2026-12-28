"""本机工作台启动入口，父进程保留监听端口并按请求更换自己的子进程。"""

import argparse
import multiprocessing as mp
import os
import socket
from multiprocessing.synchronize import Event

import uvicorn

# 只有主动完成重启流程的子进程返回该值，启动错误或意外退出不触发循环。
RESTART = 75


class WorkerConfig(uvicorn.Config):
    """由工作台父进程管理的 Uvicorn 子进程配置。"""

    @property
    def use_subprocess(self) -> bool:
        """在 Windows 使用可共享监听套接字的事件循环，避免重复绑定完成端口。"""
        return True


def _worker(listener: socket.socket, stop: Event) -> None:
    """每次由新解释器载入应用，退出前等待 Uvicorn 完成在途请求。"""
    from app.main import create_app

    parent = mp.parent_process()
    requested = False

    def restart() -> None:
        """仅向当前 Uvicorn 实例请求正常关闭，保留父进程的监听套接字。"""
        nonlocal requested
        requested = True
        server.should_exit = True

    async def check_parent() -> None:
        """父进程结束或终端请求停止时，避免遗留孤立服务。"""
        if stop.is_set() or (parent is not None and not parent.is_alive()):
            server.should_exit = True

    config = WorkerConfig(
        create_app(restart=restart),
        proxy_headers=False,
        callback_notify=check_parent,
        timeout_notify=1,
    )
    server = uvicorn.Server(config)
    try:
        server.run(sockets=[listener])
    except KeyboardInterrupt:
        return
    if requested and not stop.is_set():
        raise SystemExit(RESTART)


def supervise(listener: socket.socket, stop: Event) -> None:
    """等待旧进程完全退出，再在同一监听端口启动新进程。

    Args:
        listener: 由本地启动入口独占的已绑定套接字。
        stop: 终端或测试请求结束服务时设置的跨进程事件。
    """
    context = mp.get_context("spawn")
    while not stop.is_set():
        worker = context.Process(target=_worker, args=(listener, stop))
        worker.start()
        try:
            worker.join()
        except KeyboardInterrupt:
            stop.set()
            worker.join()
            return
        if worker.exitcode != RESTART:
            if worker.exitcode and not stop.is_set():
                raise RuntimeError(f"服务进程退出，退出码为 {worker.exitcode}")
            return


def main() -> None:
    """只绑定本机回环地址，端口冲突时退出，不尝试终止占用者。"""
    parser = argparse.ArgumentParser(description="启动可从工作台重启的本机服务")
    parser.add_argument("--port", type=int, default=8010, help="本机端口，默认为 8010")
    port = parser.parse_args().port
    if not 1 <= port <= 65535:
        parser.error("端口范围为 1 到 65535")
    # 只在工作台进程中启用，避免测试或命令行导入模型模块时写入运行库。
    from app.core import ROOT, Settings
    from app.telemetry import metrics_path

    target = metrics_path(ROOT)
    if target is not None:
        if target.resolve() == Settings.from_env().database.resolve():
            parser.error("请使用独立的模型计量库")
        os.environ["SWANLAB_METRICS_DB"] = str(target)
    with socket.socket() as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
            listener.listen()
        except OSError as exc:
            parser.error(f"无法监听端口 {port}，请尝试其他端口。{exc}")
        print(f"工作台地址 http://127.0.0.1:{port}/ ，按 Ctrl+C 停止服务。", flush=True)
        supervise(listener, mp.get_context("spawn").Event())


if __name__ == "__main__":
    main()
