#!/usr/bin/env python3
"""Read the Gemini observatory weather and roof status."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_ENDPOINT = "http://47.109.186.91/api/weather/latest"


def fetch_status(endpoint: str, timeout: float = 15.0) -> dict[str, object]:
    request = Request(endpoint, headers={"User-Agent": "gemini-observatory-status/1.0"})
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        data = json.load(response)
    if not isinstance(data, dict):
        raise RuntimeError("weather response is not a JSON object")
    return data


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def assess(data: dict, now: datetime | None = None, roof_max_age: int = 7200) -> dict:
    now = now or datetime.now(timezone.utc)
    roof_state = data.get("RoofState")
    roof_observed_at = data.get("RoofObservedAt")
    roof_age = None
    if roof_observed_at:
        roof_age = max(0, int((now - parse_timestamp(roof_observed_at)).total_seconds()))
    weather_age = data.get("AgeSeconds")
    weather_fresh = isinstance(weather_age, (int, float)) and weather_age <= 900
    roof_fresh = roof_age is not None and roof_age <= roof_max_age
    ready = weather_fresh and roof_state == "open" and roof_fresh
    return {
        "ready_for_observation": ready,
        "weather_fresh": weather_fresh,
        "roof_fresh": roof_fresh,
        "roof_age_seconds": roof_age,
        "weather_age_seconds": weather_age,
        "roof_state": roof_state,
    }


def wind_ms(value: object) -> str:
    try:
        return f"{float(str(value)) / 3.6:.1f} m/s"
    except (TypeError, ValueError):
        return "未知"


def print_report(data: dict[str, object], result: dict[str, object]) -> None:
    roof_state = data.get("RoofState")
    roof = {"open": "打开", "closed": "关闭"}.get(str(roof_state), "未知")
    weather_age = result["weather_age_seconds"]
    weather_age_text = f"{int(float(weather_age) / 60)} 分钟前" if isinstance(weather_age, (int, float)) else "未知"
    roof_age = result["roof_age_seconds"]
    roof_age_text = f"{int(roof_age // 60)} 分钟前" if roof_age is not None else "未知"
    print(f"观测条件: {'满足' if result['ready_for_observation'] else '不满足'}")
    print(f"数据时间: {data.get('Date', '未知')} {data.get('Time', '')}".rstrip())
    print(f"天气: {data.get('CloudState', '未知')}，温度 {data.get('Temper', '未知')}°C，湿度 {data.get('Hum', '未知')}%")
    print(f"风速: {wind_ms(data.get('GustSpeed'))}，降雨: {data.get('AAGRainState', '未知')}，气压: {data.get('AtmPressure', '未知')} hPa")
    print(f"天气数据: {weather_age_text}")
    print(f"平移顶: {roof}，状态记录于 {data.get('RoofObservedAt', '未知')}（{roof_age_text}）")
    if not result["weather_fresh"]:
        print("原因: 气象数据超过 15 分钟未更新")
    if data.get("RoofState") != "open":
        print("原因: 平移顶不是打开状态")
    elif not result["roof_fresh"]:
        print("原因: 平移顶状态记录超过允许时限")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="查询双子天文台气象和平移顶状态")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help="天气 JSON 接口")
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--roof-max-age", type=int, default=7200, help="平移顶状态最大有效秒数")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON")
    args = parser.parse_args(argv)
    try:
        data = fetch_status(args.endpoint, args.timeout)
        result = assess(data, roof_max_age=args.roof_max_age)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
        print(f"查询失败: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps({"data": data, "assessment": result}, ensure_ascii=False, indent=2))
    else:
        print_report(data, result)
    return 0 if result["ready_for_observation"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
