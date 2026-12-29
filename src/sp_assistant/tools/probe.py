"""Phase 0 non-invasive environment probe for Silver Palace (1080p window & capture check)."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass

import cv2

from sp_assistant.core.context import SPContext
from sp_assistant.core.resolution import BASE_HEIGHT, BASE_WIDTH


@dataclass
class ProbeReport:
    is_admin: bool
    ocr_available: bool
    window_found: bool
    window_title: str = ""
    process_name: str = ""
    pid: int = 0
    client_width: int = 0
    client_height: int = 0
    is_native_1080p: bool = False
    is_foreground: bool = False
    capture_ok: bool = False
    capture_mean_luma: float = 0.0
    capture_path: str = ""
    detected_screen: str = ""
    screen_calibration: dict[str, dict[str, int]] | None = None
    notes: list[str] | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def run_environment_probe(ctx: SPContext, save_capture: bool = True) -> ProbeReport:
    """Inspect window detection, 1080p client size, admin status, and capture quality."""
    notes: list[str] = []
    is_admin = ctx.controller.is_admin()
    ocr_ok = ctx.vision.ocr_available
    cal = ctx.screen_registry.calibration_summary()

    if not is_admin and not ctx.dry_run:
        notes.append("当前非管理员权限：若《白银之城》以管理员身份运行，键鼠模拟需要同级权限。")
    if not ocr_ok:
        notes.append("未安装可选依赖 rapidocr-onnxruntime：可运行 `uv sync --extra ocr` 启用本地 OCR。")

    win = ctx.controller.get_window_info()
    if win is None:
        notes.append(
            "未检测到《白银之城》游戏窗口。请先启动游戏并设为 1920x1080 窗口模式，或在配置中补充真实窗口标题/进程名。"
        )
        return ProbeReport(
            is_admin=is_admin,
            ocr_available=ocr_ok,
            window_found=False,
            screen_calibration=cal,
            notes=notes,
        )

    is_1080p = (win.client_width == BASE_WIDTH and win.client_height == BASE_HEIGHT)
    is_16_9 = abs((win.client_width / max(1, win.client_height)) - (16.0 / 9.0)) < 0.01
    if not is_1080p:
        if is_16_9:
            notes.append(
                f"当前客户区为标准 16:9 ({win.client_width}x{win.client_height})：截图将自动等比归一化到 1920x1080，点击坐标会自动等比缩放回 {win.client_width}x{win.client_height}，可直接用于建档与运行。"
            )
        else:
            notes.append(
                f"当前客户区为非 16:9 比例 ({win.client_width}x{win.client_height})：建议改选 1600x900 或 1920x1080（标准 16:9），避免界面边距比例偏移。"
            )

    capture_ok = False
    mean_luma = 0.0
    capture_path_str = ""
    detected_screen = ""

    try:
        frame = ctx.controller.capture()
        mean_luma = round(float(frame.mean()), 2)
        capture_ok = mean_luma >= 1.0 or ctx.dry_run
        if mean_luma < 1.0 and not ctx.dry_run:
            notes.append("截屏平均亮度 < 1.0（疑似黑屏）：请尝试切换游戏为无边框/窗口模式。")
        if save_capture:
            out_dir = ctx.project_root / "captures"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / f"probe_{time.strftime('%Y%m%d_%H%M%S')}.png"
            ok, encoded = cv2.imencode(".png", frame)
            if ok:
                out_file.write_bytes(encoded.tobytes())
                capture_path_str = str(out_file)
        sid, score = ctx.screen_registry.detect_screen(frame, ctx.vision)
        if sid:
            detected_screen = f"{sid} (score={score})"
    except Exception as exc:
        notes.append(f"截屏测试失败：{exc}")

    return ProbeReport(
        is_admin=is_admin,
        ocr_available=ocr_ok,
        window_found=True,
        window_title=win.title,
        process_name=win.process_name,
        pid=win.pid,
        client_width=win.client_width,
        client_height=win.client_height,
        is_native_1080p=is_1080p,
        is_foreground=win.is_foreground,
        capture_ok=capture_ok,
        capture_mean_luma=mean_luma,
        capture_path=capture_path_str,
        detected_screen=detected_screen,
        screen_calibration=cal,
        notes=notes,
    )
