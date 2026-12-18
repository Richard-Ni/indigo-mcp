#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["requests", "numpy", "matplotlib"]
# ///
"""夜间气象预报 meteogram（Windy 风格；默认哈巴湖天文台，可换任意站点）。

坐标默认取在线设备 702nana-哈巴湖（CAM-d745e5ae851a5429）的
Mount Agent.GEOGRAPHIC_COORDINATES：37.74083333, 107.0794444。
数据：Open-Meteo ECMWF IFS（ecmwf_ifs025）。
布局（自上而下，横轴统一为当地时间，夜间 = 当天日落 → 次日日出）：
  日期表头 / 小时刻度 / 天气图标（太阳高度渐变背景：黄金时间→民用→航海→天文夜）/
  气温+露点（彩色带 + 数字）/ 风（风级色带 + 风向箭头 + 级数）/
  云量剖面（灰度高度）+ 气压线 + 降水柱 + 云底(ft)
stdout 末尾的 MEDIA:<path> 由 cron 以原生图片附件发出。

用法：
    uv run --script scripts/observatory_meteogram.py                 # 默认哈巴湖
    uv run --script scripts/observatory_meteogram.py         --name 双子天文台 --lat 26.71666667 --lon 100.0333333         --out /tmp/gemini-night-cloud.png --state /tmp/state.json --no-state
选项：--name --lat --lon --out --state --force --no-state
"""
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path

np = None
mdates = None
pe = None
plt = None
requests = None
LinearSegmentedColormap = None
Normalize = None
Ellipse = None


def _ensure_deps() -> None:
    """按需加载 numpy / matplotlib / requests（脚本可被 import 做单测而不触发绘图依赖）。

    cron 调度器用自己的 python `exec` 本脚本，没有这些第三方包：按脚本头部 PEP-723
    依赖元数据用 `uv run --script <自身>` 重跑并把输出转发回来。
    """
    global np, mdates, pe, plt, requests, LinearSegmentedColormap, Normalize, Ellipse
    if plt is not None:
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.dates as _mdates
        import matplotlib.patheffects as _pe
        import matplotlib.pyplot as _plt
        import numpy as _np
        import requests as _requests
        from matplotlib.colors import LinearSegmentedColormap as _lsc
        from matplotlib.colors import Normalize as _norm
        from matplotlib.patches import Ellipse as _ellipse
    except ImportError:
        if os.environ.get("HABAHU_UV_REEXEC") == "1":
            raise
        import shutil
        import subprocess

        uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
        me = globals().get("__file__") or str(
            Path.home() / ".hermes" / "scripts" / "habahu-night-cloud-forecast.py"
        )
        proc = subprocess.run(
            [uv, "run", "--script", me, *sys.argv[1:]],
            env=dict(os.environ, HABAHU_UV_REEXEC="1"),
            capture_output=True,
            text=True,
        )
        sys.stdout.write(proc.stdout)
        if proc.returncode != 0:
            sys.stderr.write(proc.stderr[-4000:])
        raise SystemExit(proc.returncode)
    mdates, pe, plt, np, requests = _mdates, _pe, _plt, _np, _requests
    LinearSegmentedColormap, Normalize, Ellipse = _lsc, _norm, _ellipse


def sun_altitude_deg(t_utc: dt.datetime, lat: float, lon: float) -> float:
    """太阳高度角（度）；纯标准库低精度公式，与 station-status-report 一致。"""
    n = t_utc.timestamp() / 86400.0 + 2440587.5 - 2451545.0
    Lg = (280.460 + 0.9856474 * n) % 360
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians(Lg + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ha = math.radians(((18.697374558 + 24.06570982441908 * n) % 24 + lon / 15.0) * 15.0) - ra
    return math.degrees(math.asin(
        math.sin(math.radians(lat)) * math.sin(dec)
        + math.cos(math.radians(lat)) * math.cos(dec) * math.cos(ha)))

LAT = 37.74083333      # 哈巴湖（702nana-哈巴湖 Mount Agent.GEOGRAPHIC_COORDINATES）
LON = 107.0794444
SITE_NAME = "哈巴湖天文台"
TZ = dt.timezone(dt.timedelta(hours=8))
STATE = Path.home() / ".hermes" / "cache" / "habahu-night-cloud-forecast.json"
CHART_DIR = Path("/tmp")
URL = "https://api.open-meteo.com/v1/forecast"
MODEL = "ecmwf_ifs025"
LEVELS = [1000, 925, 850, 700, 600, 500, 400, 300, 250, 200, 150, 100]
SURFACE = [
    "temperature_2m", "dew_point_2m", "precipitation", "precipitation_probability",
    "wind_speed_10m", "wind_direction_10m", "wind_gusts_10m", "pressure_msl",
    "cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high",
]
BG = "#f1effc"          # Windy 夜间淡紫底色
LABEL_GREY = "#8b8b95"


def fetch(lat: float = LAT, lon: float = LON) -> dict:
    _ensure_deps()
    hourly = (
        [f"cloud_cover_{l}hPa" for l in LEVELS]
        + [f"geopotential_height_{l}hPa" for l in LEVELS]
        + SURFACE
    )
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": ",".join(hourly),
        "daily": "sunrise,sunset",
        "timezone": "Asia/Shanghai",
        "forecast_days": 2,
        "models": MODEL,
    }
    last = None
    for _ in range(3):
        try:
            r = requests.get(URL, params=params, timeout=120)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError(f"open-meteo fetch failed: {last}")


def _parse(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value).replace(tzinfo=TZ)


def _beaufort(speed_kmh: float) -> int:
    """蒲福风级（0-12），由 km/h 换算。"""
    ms = speed_kmh / 3.6
    limits = [0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7]
    for i, limit in enumerate(limits):
        if ms < limit:
            return i
    return 12


def _cloud_patch(ax, xn, yn, sx, scale=1.05, fc="#98a0ab"):
    """矢量云图标：三个椭圆 + 底椭圆，坐标用 axes fraction（x 乘 sx 保持圆形）。"""
    u = scale
    tr = ax.transAxes
    for dx, dy, r in ((-0.42, -0.02, 0.23), (0.0, 0.10, 0.32), (0.42, -0.02, 0.23)):
        ax.add_patch(Ellipse((xn + dx * u * sx, yn + dy * u), width=2 * r * u * sx, height=2 * r * u,
                             facecolor=fc, edgecolor="none", zorder=3, clip_on=False, transform=tr))
    ax.add_patch(Ellipse((xn, yn - 0.12 * u), width=1.30 * u * sx, height=0.52 * u,
                         facecolor=fc, edgecolor="none", zorder=4, clip_on=False, transform=tr))


def draw(payload: dict, night_start: dt.datetime, night_end: dt.datetime, out: Path,
         name: str = SITE_NAME, lat: float = LAT, lon: float = LON) -> None:
    _ensure_deps()
    hourly = payload["hourly"]
    all_times = [_parse(t) for t in hourly["time"]]
    idx = [i for i, t in enumerate(all_times) if night_start <= t <= night_end]
    if not idx:
        raise RuntimeError("no night hours in forecast")
    times = [all_times[i] for i in idx]

    def series(key: str) -> list:
        src = hourly.get(key) or []
        return [src[i] if i < len(src) else None for i in idx]

    def nums(key: str) -> list:
        return [float("nan") if v is None else float(v) for v in series(key)]

    temp = nums("temperature_2m")
    dew = nums("dew_point_2m")
    precip = [0.0 if v != v else v for v in nums("precipitation")]
    wspeed = [0.0 if v != v else v for v in nums("wind_speed_10m")]
    wdir = [0.0 if v != v else v for v in nums("wind_direction_10m")]
    pressure = nums("pressure_msl")
    cloud_total = [0.0 if v != v else v for v in nums("cloud_cover")]
    bft = [_beaufort(s) for s in wspeed]

    heights, coverage = [], []
    for level in LEVELS:
        geo = series(f"geopotential_height_{level}hPa")
        cloud = series(f"cloud_cover_{level}hPa")
        pairs = [(g, c) for g, c in zip(geo, cloud) if g is not None]
        if not pairs:
            continue
        heights.append(float(np.mean([g for g, _ in pairs])) / 1000.0)
        coverage.append([np.nan if c is None else float(c) for c in cloud])
    if not coverage:
        raise RuntimeError("no pressure level cloud data in response")

    data = np.array(coverage, dtype=float)  # rows = levels, cols = hours
    elevation_km = float(payload.get("elevation") or 0) / 1000.0
    ground_km = max(elevation_km, heights[0] - 0.5)
    keep = [i for i, h in enumerate(heights) if h >= ground_km - 0.05]
    heights = [heights[i] for i in keep]
    data = data[keep]

    x = mdates.date2num(times)
    y = np.array(heights)
    hw = 0.5 / 24.0  # 半小时（date2num 的单位是“天”）
    ex = np.empty(len(x) + 1)
    ex[1:-1] = (x[:-1] + x[1:]) / 2
    ex[0], ex[-1] = x[0] - hw, x[-1] + hw
    ey = np.empty(len(y) + 1)
    ey[0] = ground_km
    ey[1:-1] = (y[:-1] + y[1:]) / 2
    ey[-1] = y[-1] + (y[-1] - y[-2]) / 2
    top_km = ey[-1]

    plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    fig = plt.figure(figsize=(19.0, 6.8), dpi=150)
    fig.patch.set_facecolor("white")
    L, W = 0.058, 0.918  # 面板左右边界
    ax_day = fig.add_axes([L, 0.934, W, 0.026])
    ax_hr = fig.add_axes([L, 0.906, W, 0.024])
    ax_ic = fig.add_axes([L, 0.840, W, 0.062])
    ax_t = fig.add_axes([L, 0.710, W, 0.126])
    ax_w = fig.add_axes([L, 0.602, W, 0.100])
    ax_c = fig.add_axes([L, 0.075, W, 0.523])
    ax_b = fig.add_axes([L, 0.032, W, 0.038])
    all_ax = (ax_day, ax_hr, ax_ic, ax_t, ax_w, ax_c, ax_b)
    for a in all_ax:
        a.set_xlim(x[0] - hw, x[-1] + hw)

    def strip(a):
        for side in ("top", "right", "left", "bottom"):
            a.spines[side].set_visible(False)
        a.set_yticks([])
        a.tick_params(axis="both", which="both", bottom=False, left=False,
                      labelbottom=False, labelleft=False)
        a.set_facecolor(BG)

    # ---------- 日期表头 ----------
    strip(ax_day)
    ax_day.set_facecolor("white")
    ax_day.set_ylim(0, 1)
    dates = sorted({t.date() for t in times})
    if len(dates) > 1:
        mid = mdates.date2num(dt.datetime.combine(dates[1], dt.time(0, 0), tzinfo=TZ))
        date_edges = [(x[0] - hw, mid, dates[0]), (mid, x[-1] + hw, dates[1])]
    else:
        date_edges = [(x[0] - hw, x[-1] + hw, dates[0])]
    for x0, x1, d in date_edges:
        label = f"{d:%m-%d}" + (" 夜" if d == dates[0] else "")
        cx = (x0 + x1) / 2 - 0.12 * (x1 - x0)
        ax_day.text(cx, 0.5, label, ha="center", va="center", fontsize=12.5,
                    color="#3b3b45", fontweight="bold")
        ax_day.text(cx + 0.16 * (x1 - x0), 0.5, "●", ha="center", va="center",
                    fontsize=9, color="#f2c94c")
        ax_day.axvline(x0, color="white", lw=2)
    ax_day.axvline(x[-1] + hw, color="white", lw=2)

    # ---------- 小时刻度 ----------
    strip(ax_hr)
    ax_hr.set_ylim(0, 1)
    for xi, t in zip(x, times):
        ax_hr.text(xi, 0.5, f"{t:%H}时", ha="center", va="center", fontsize=8.5, color="#9b9ba5")

    # ---------- 天气图标（矢量：Windy 风格云/雨/月） ----------
    strip(ax_ic)
    ax_ic.set_ylim(0, 1)

    # 天空阶段背景：黄金时间(0~-3°)→民用(-6°)→航海(-12°)→天文夜(-18°)，连续渐变
    alt_stops = [(-24, "#181a38"), (-18, "#2a2e5b"), (-12, "#5965b3"), (-6, "#c374a8"),
                 (-3, "#f0a05e"), (0, "#ffd489"), (6, "#eef5ff")]
    alt_norm = Normalize(vmin=-24, vmax=6)
    alt_cmap = LinearSegmentedColormap.from_list(
        "sky_phase", [(alt_norm(a), c) for a, c in alt_stops]
    )
    edges_f = np.linspace(x[0] - hw, x[-1] + hw, 601)
    centers_f = (edges_f[:-1] + edges_f[1:]) / 2
    alts_f = np.array([sun_altitude_deg(mdates.num2date(v, tz=dt.timezone.utc), lat, lon)
                       for v in centers_f])
    ax_ic.pcolormesh(edges_f, [0, 1], alts_f[None, :], cmap=alt_cmap, norm=alt_norm,
                     shading="flat", zorder=0.5)
    hour_alt = [sun_altitude_deg(t.astimezone(dt.timezone.utc), lat, lon) for t in times]
    ax_ic.text(-0.006, 0.5, "天气", transform=ax_ic.transAxes, ha="right", va="center",
               fontsize=8, color=LABEL_GREY)

    p_ic = ax_ic.get_position()
    sx = (p_ic.height * fig.get_figheight()) / (p_ic.width * fig.get_figwidth())
    for xi, tc, pv, tv, av in zip(x, cloud_total, precip, temp, hour_alt):
        xn = float((xi - (x[0] - hw)) / ((x[-1] + hw) - (x[0] - hw)))
        dark = av < -6
        cloud_fc = "#d9dfea" if dark else "#8d8c92"
        if pv >= 0.1:
            _cloud_patch(ax_ic, xn, 0.58, sx, fc=cloud_fc)
            drop = "#7fb6ef" if dark else "#4a90d9"
            for dx in (-0.22, 0.02, 0.26):
                ax_ic.add_patch(Ellipse((xn + dx * sx, 0.14), width=0.11 * sx, height=0.18,
                                        facecolor=drop, edgecolor="none", zorder=4, clip_on=False,
                                        transform=ax_ic.transAxes))
        elif tc >= 30:
            _cloud_patch(ax_ic, xn, 0.42, sx, fc=cloud_fc)
        else:
            # 晴夜：月牙（大圆用该小时背景色小圆遮挡）
            ax_ic.add_patch(Ellipse((xn, 0.52), width=0.68 * sx, height=0.68,
                                    facecolor="#e6ecf7" if dark else "#8ea9c9",
                                    edgecolor="none", zorder=3, clip_on=False,
                                    transform=ax_ic.transAxes))
            ax_ic.add_patch(Ellipse((xn + 0.24 * sx, 0.62), width=0.60 * sx, height=0.60,
                                    facecolor=alt_cmap(alt_norm(av)), edgecolor="none",
                                    zorder=4, clip_on=False, transform=ax_ic.transAxes))

    # ---------- ① 气温 + 露点（Windy 数字带） ----------
    strip(ax_t)
    ax_t.set_ylim(0, 1)
    temp_cmap = LinearSegmentedColormap.from_list(
        "windy_temp", ["#9f8cf0", "#8ecae6", "#88d4b2", "#a8dc86", "#d7e87f",
                       "#f4d77a", "#f2b36b", "#ef9055"]
    )
    dew_cmap = LinearSegmentedColormap.from_list(
        "windy_dew", ["#c7d2fe", "#a5b4fc", "#93c5fd", "#7dd3fc", "#67e8f9"]
    )
    tnorm = Normalize(vmin=-25, vmax=30)
    dnorm = Normalize(vmin=-30, vmax=20)
    tcol = np.array([[temp_cmap(tnorm(v)) for v in temp]])
    dcol = np.array([[dew_cmap(dnorm(v)) for v in dew]])
    ax_t.pcolormesh(ex, [0.48, 1.0], tcol, shading="flat")
    ax_t.pcolormesh(ex, [0.0, 0.48], dcol, shading="flat")
    for xi, tv, dv in zip(x, temp, dew):
        if tv == tv:
            ax_t.text(xi, 0.73, f"{tv:.0f}°", ha="center", va="center", fontsize=10.5,
                      fontweight="bold", color="#1f2733")
        if dv == dv:
            ax_t.text(xi, 0.24, f"{dv:.0f}°", ha="center", va="center", fontsize=9,
                      color="#2f6fd0")
    ax_t.text(-0.006, 0.74, "温度", transform=ax_t.transAxes, ha="right", va="center",
              fontsize=8, color=LABEL_GREY)
    ax_t.text(-0.006, 0.24, "露点", transform=ax_t.transAxes, ha="right", va="center",
              fontsize=8, color=LABEL_GREY)

    # ---------- ② 风（色带 + 箭头 + 级数） ----------
    strip(ax_w)
    ax_w.set_ylim(0, 1)
    wind_cmap = LinearSegmentedColormap.from_list(
        "windy_wind", ["#e8f7c8", "#b7e98a", "#7fd878", "#4fcf95", "#4bc4bf",
                       "#4bb1e2", "#4a8fdd", "#5a6bd0"]
    )
    ax_w.pcolormesh(ex, [0, 1], np.array([bft], dtype=float), cmap=wind_cmap,
                    vmin=0, vmax=7, shading="flat")
    pos = ax_w.get_position()
    aspect = (pos.width * fig.get_figwidth()) / max(1e-6, pos.height * fig.get_figheight())
    for xi, level, direction in zip(x, bft, wdir):
        xn = float((xi - (x[0] - hw)) / ((x[-1] + hw) - (x[0] - hw)))
        to = math.radians((direction + 180.0) % 360.0)
        dx = 0.011 * math.sin(to)
        dy = 0.011 * math.cos(to) * aspect
        ax_w.annotate(
            "", xy=(xn + dx, 0.70 + dy), xytext=(xn - dx, 0.70 - dy),
            xycoords="axes fraction", textcoords="axes fraction",
            arrowprops=dict(arrowstyle="-|>", color="#1f2733", lw=1.5, mutation_scale=11),
            annotation_clip=False,
        )
        ax_w.text(xn, 0.22, f"{level}级", ha="center", va="center", fontsize=8.5,
                  fontweight="bold", color="white", transform=ax_w.transAxes,
                  path_effects=[pe.withStroke(linewidth=1.6, foreground="#2f6b45")])
    ax_w.text(-0.006, 0.5, "风", transform=ax_w.transAxes, ha="right", va="center",
              fontsize=8, color=LABEL_GREY)

    # ---------- ③ 云量剖面（灰度 + 高度轴） ----------
    ax_c.set_facecolor(BG)
    cloud_cmap = LinearSegmentedColormap.from_list(
        "cloud_grey", ["#f7f5fc", "#e7e5ef", "#d2d0dc", "#b8b6c4", "#9c9aaa", "#7e7c8c", "#62606d"]
    )
    xc = (ex[:-1] + ex[1:]) / 2
    ax_c.contourf(xc, y, data, levels=np.arange(0, 101, 10), cmap=cloud_cmap,
                  antialiased=True, zorder=2)
    ax_c.contour(xc, y, data, levels=[50, 80], colors=["#8f8d9c"], linewidths=0.5, alpha=0.6, zorder=3)
    ax_c.set_ylim(ground_km, top_km)
    for side in ("top", "left", "right"):
        ax_c.spines[side].set_visible(False)
    ax_c.spines["bottom"].set_color("#d0d0d8")
    tick_vals = [v for v in (1, 1.5, 2.5, 3.5, 4.5, 6, 9, 12) if ground_km + 0.05 < v < top_km]
    ax_c.set_yticks(tick_vals)
    ax_c.set_yticklabels([f"{v:g}km" for v in tick_vals], fontsize=7, color=LABEL_GREY)
    ax_c.tick_params(axis="y", left=True, right=True, labelleft=True, labelright=False,
                     length=2, colors=LABEL_GREY)
    ax_c.tick_params(axis="x", bottom=False, labelbottom=False)
    for v in tick_vals:
        ax_c.axhline(v, color="#dcdce4", ls=(0, (2, 3)), lw=0.5, zorder=1)
        ax_c.text(1.004, v, f"{v:g}km", transform=ax_c.get_yaxis_transform(), ha="left",
                  va="center", fontsize=7, color=LABEL_GREY, clip_on=False)
    ax_c.axhline(ground_km, color="#d08a4b", lw=1.0)
    ax_c.text(x[-1] + hw - 0.05 * (x[-1] - x[0]), ground_km + (top_km - ground_km) * 0.015,
              f"地面 ~{ground_km:.1f} km", fontsize=7, color="#f0d3ae", ha="right")
    # 气压线（细灰）
    if any(v == v for v in pressure):
        ax_p = ax_c.twinx()
        ax_p.plot(x, pressure, color="#9aa3af", lw=1.0, alpha=0.85)
        pv = [v for v in pressure if v == v]
        span = max(pv) - min(pv)
        ax_p.set_ylim(min(pv) - 4.2 * span - 1, max(pv) + 0.35 * span + 1)
        ax_p.set_yticks([])
        for side in ("top", "left", "right", "bottom"):
            ax_p.spines[side].set_visible(False)
        lo_i = int(np.argmin(pressure))
        ax_p.text(x[lo_i], pressure[lo_i], f"{pressure[lo_i]:.0f} hPa", ha="center", va="bottom",
                  fontsize=6.5, color="#7b8698")
    # 降水柱（云图底部叠加）
    pmax = max(precip) if precip else 0.0
    if pmax > 0:
        scale = (top_km - ground_km) * 0.35 / max(pmax, 0.5)
        bars = [ground_km + v * scale for v in precip]
        ax_c.bar(x, [b - ground_km for b in bars], bottom=ground_km, width=0.5 / 24.0,
                 color="#1f6fe5", edgecolor="none", zorder=6)
        for xi, v, b in zip(x, precip, bars):
            if v >= 0.05:
                ax_c.text(xi, b, f"{v:.1f}mm", ha="center", va="bottom", fontsize=6,
                          color="white", zorder=7,
                          bbox=dict(boxstyle="round,pad=0.16", fc="#1d4ed8", ec="none"))
    ax_c.text(-0.006, 0.93, "云量", transform=ax_c.transAxes, ha="right", va="center",
              fontsize=8, color=LABEL_GREY)

    # ---------- ④ 云底（ft） ----------
    strip(ax_b)
    ax_b.set_ylim(0, 1)
    for i, xi in enumerate(x):
        base_ft = None
        for lvl in LEVELS:
            cv = series(f"cloud_cover_{lvl}hPa")
            gv = series(f"geopotential_height_{lvl}hPa")
            if cv and cv[i] is not None and float(cv[i]) >= 50 and gv and gv[i] is not None:
                base_ft = float(gv[i]) * 3.28084
                break
        ax_b.text(xi, 0.5, f"{base_ft:.0f}" if base_ft else "--", ha="center", va="center",
                  fontsize=7.5, color=LABEL_GREY if base_ft else "#c1c1cb")
    ax_b.text(-0.006, 0.5, "云底 ft", transform=ax_b.transAxes, ha="right", va="center",
              fontsize=8, color=LABEL_GREY)

    # 跨天分隔线（白色，像 Windy 的列分隔）
    if len(dates) > 1:
        mid_line = mdates.date2num(dt.datetime.combine(dates[1], dt.time(0, 0), tzinfo=TZ))
        for a in all_ax:
            a.axvline(mid_line, color="white", lw=1.6)

    fig.text(
        0.008, 0.988,
        f"{name} 夜间气象预报（ECMWF）  {night_start:%m-%d %H:%M} → {night_end:%m-%d %H:%M}（北京时间）",
        fontsize=11.5, color="#2b2b35", ha="left", va="top",
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    plt.close(fig)

    # 简短数值摘要
    total = [v for v in series("cloud_cover") if v is not None]
    if total:
        arr = np.array([float(v) for v in total])
        best_i = int(np.argmin(arr))
        print(f"夜间平均总云：{arr.mean():.0f}%（最低 {arr.min():.0f}%，最高 {arr.max():.0f}%）")
        print(f"夜间最优：{times[best_i]:%H:%M} 总云 {arr[best_i]:.0f}%")
    valid_t = [v for v in temp if v == v]
    if valid_t:
        print(f"气温 {min(valid_t):.0f}℃ ~ {max(valid_t):.0f}℃；最大风力 {max(bft)} 级；累计降水 {sum(precip):.1f} mm")


def main() -> None:
    now = dt.datetime.now(TZ)
    name, lat, lon = SITE_NAME, LAT, LON
    out_path = None
    state_path = STATE
    force = False
    no_state = False
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--name" and i + 1 < len(argv):
            name = argv[i + 1]; i += 2
        elif a == "--lat" and i + 1 < len(argv):
            lat = float(argv[i + 1]); i += 2
        elif a == "--lon" and i + 1 < len(argv):
            lon = float(argv[i + 1]); i += 2
        elif a == "--out" and i + 1 < len(argv):
            out_path = Path(argv[i + 1]); i += 2
        elif a == "--force":
            force = True; i += 1
        elif a == "--state" and i + 1 < len(argv):
            state_path = Path(argv[i + 1]); i += 2
        elif a == "--no-state":
            no_state = True; i += 1
        else:
            i += 1
    state = {}
    if state_path.exists() and not no_state:
        try:
            state = json.loads(state_path.read_text())
        except Exception:
            state = {}
    if not force and not no_state and state.get("reported_date") == now.date().isoformat():
        return
    payload = fetch(lat, lon)
    daily = payload["daily"]
    night_start = _parse(daily["sunset"][0])
    night_end = _parse(daily["sunrise"][1])
    if out_path is None:
        out_path = CHART_DIR / f"habahu-night-cloud-{now:%Y%m%d}.png"
    print(f"{name} 夜间气象预报（ECMWF，Open-Meteo）")
    print(f"发布时间：{now:%Y-%m-%d %H:%M} CST ｜ 坐标 {lat:.4f}°N, {lon:.4f}°E")
    print(f"夜间时段：{night_start:%m-%d %H:%M} → 次日 {night_end:%H:%M}（当地时间）")
    draw(payload, night_start, night_end, out_path, name, lat, lon)
    print(f"MEDIA:{out_path}")
    if not no_state:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(
            json.dumps({"reported_date": now.date().isoformat(), "chart": str(out_path)}, ensure_ascii=False)
        )


if __name__ == "__main__":
    main()
