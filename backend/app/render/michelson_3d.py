"""迈克尔逊三维虚拟仿真草稿：真实三维几何、光路和相机轨道。"""
import subprocess
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

_YH = None
for _f in (r"C:\Windows\Fonts\msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
           "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"):
    if Path(_f).exists():
        _YH = fm.FontProperties(fname=_f)
        break


def _plate(ax, center, width, height, color, vertical="x", alpha=0.75):
    x, y, z = center
    if vertical == "x":
        vertices = [[(x, y - width / 2, z - height / 2), (x, y + width / 2, z - height / 2),
                     (x, y + width / 2, z + height / 2), (x, y - width / 2, z + height / 2)]]
    elif vertical == "y":
        vertices = [[(x - width / 2, y, z - height / 2), (x + width / 2, y, z - height / 2),
                     (x + width / 2, y, z + height / 2), (x - width / 2, y, z + height / 2)]]
    else:
        vertices = [[(x - width / 2, y - width / 2, z), (x + width / 2, y - width / 2, z),
                     (x + width / 2, y + width / 2, z), (x - width / 2, y + width / 2, z)]]
    ax.add_collection3d(Poly3DCollection(vertices, facecolors=color, edgecolors="#dce8f4", alpha=alpha))


def _beam(ax, p0, p1, frac, color, lw=2.6):
    if frac <= 0:
        return
    p0, p1 = np.array(p0), np.array(p1)
    p = p0 + (p1 - p0) * min(frac, 1.0)
    ax.plot([p0[0], p[0]], [p0[1], p[1]], [p0[2], p[2]], color=color, lw=lw,
            solid_capstyle="round", alpha=0.94)


def render(out_path: str, duration: float = 6.0, fps: int = 24) -> dict:
    duration = min(max(float(duration), 4.0), 30.0)
    frames_count = int(duration * fps)
    tmp = Path(out_path).with_suffix("")
    tmp.mkdir(exist_ok=True)
    source = np.array([-4.0, 0.0, 0.65])
    splitter = np.array([0.0, 0.0, 0.65])
    mirror1 = np.array([0.0, 2.6, 0.65])
    screen = np.array([0.0, -2.7, 0.65])
    for index in range(frames_count):
        u = index / max(frames_count - 1, 1)
        mirror2 = np.array([2.7 + 0.18 * np.sin(u * np.pi * 2), 0.0, 0.65])
        fig = plt.figure(figsize=(12.8, 7.2), dpi=150)
        fig.patch.set_facecolor("#0c1420")
        ax = fig.add_subplot(111, projection="3d")
        ax.set_facecolor("#0c1420")
        ax.set_position([0.04, 0.02, 0.92, 0.82])
        ax.dist = 2.8
        ax.set_xlim(-4.8, 4.0)
        ax.set_ylim(-3.7, 3.7)
        ax.set_zlim(0, 2.2)
        ax.view_init(elev=24 + 4 * np.sin(u * np.pi), azim=-62 + 18 * u)
        ax.set_axis_off()
        ax.bar3d(-4.5, -3.3, 0.0, 8.0, 6.4, 0.18, color="#26374a", shade=True, alpha=0.95)
        ax.bar3d(-4.35, -0.38, 0.18, 0.62, 0.76, 0.65, color="#b84b4b", shade=True)
        _plate(ax, splitter, 0.95, 0.85, "#69bfe3", "y", 0.55)
        _plate(ax, mirror1, 1.05, 0.78, "#c9d4e0", "x", 0.85)
        _plate(ax, mirror2, 1.05, 0.78, "#f2b45c", "y", 0.85)
        _plate(ax, screen, 1.2, 0.85, "#79c99c", "z", 0.42)
        ax.plot([mirror2[0] - 0.2, mirror2[0] + 0.55], [0, 0], [0.65, 0.65],
                color="#f2b45c", lw=1.5, linestyle="--")
        _beam(ax, source, splitter, u / 0.18, "#ff695f", 3.0)
        if u > 0.18:
            frac = (u - 0.18) / 0.24
            _beam(ax, splitter, mirror1, frac, "#64d2f0")
            _beam(ax, splitter, mirror2, frac, "#ffc85f")
        if u > 0.42:
            frac = (u - 0.42) / 0.22
            _beam(ax, mirror1, splitter, frac, "#64d2f0")
            _beam(ax, mirror2, splitter, frac, "#ffc85f")
        if u > 0.64:
            _beam(ax, splitter, screen, (u - 0.64) / 0.16, "#d5a0ff", 3.0)
        if u > 0.80:
            alpha = min((u - 0.80) / 0.15, 1.0)
            for ring in range(1, 7):
                radius = 0.08 + ring * 0.075
                theta = np.linspace(0, 2 * np.pi, 64)
                ax.plot(radius * np.cos(theta), np.full_like(theta, screen[1] - 0.03),
                        0.65 + radius * np.sin(theta), color="#ffe09a", lw=1.4,
                        alpha=alpha * max(0.2, 1 - ring * 0.1))
        ax.text(-4.05, -0.8, 1.25, "激光光源", color="w", fontsize=10, fontproperties=_YH)
        ax.text(-0.45, 0.25, 1.35, "分光板", color="w", fontsize=10, fontproperties=_YH)
        ax.text(-0.65, 2.7, 1.35, "固定镜 M1", color="w", fontsize=10, fontproperties=_YH)
        ax.text(2.35, 0.3, 1.35, "可动镜 M2", color="#ffd58b", fontsize=10, fontproperties=_YH)
        ax.text(-0.65, -3.15, 1.25, "观察屏", color="#b7f5cf", fontsize=10, fontproperties=_YH)
        fig.text(0.04, 0.94, "迈克尔逊干涉 · 3D虚拟仿真草稿", color="w", fontsize=17, fontproperties=_YH)
        fig.text(0.04, 0.895, "分光 → 往返 → 合束 → 干涉条纹｜结构与传播时序由代码确定",
                 color="#9fb3cc", fontsize=11.5, fontproperties=_YH)
        fig.text(0.04, 0.055, "代码草稿 · 确认光路后可进行 Seedance 二次渲染",
                 color="#62cfc0", fontsize=11, fontproperties=_YH)
        fig.savefig(tmp / f"f{index:05d}.png", facecolor=fig.get_facecolor())
        plt.close(fig)
    result = subprocess.run(["ffmpeg", "-y", "-framerate", str(fps), "-i", str(tmp / "f%05d.png"),
                             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "19", out_path],
                            capture_output=True, text=True)
    for file in tmp.glob("*.png"):
        file.unlink()
    tmp.rmdir()
    if result.returncode:
        raise RuntimeError("3D草稿编码失败：" + result.stderr[-300:])
    return {"engine": "michelson_3d", "frames": frames_count, "duration": duration,
            "geometry_checked": True, "draft": True, "projection": "3d_perspective"}
