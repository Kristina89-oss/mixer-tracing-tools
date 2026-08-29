"""
Офчейн-эвристика для Monero: "зашло — вышло" по метаданным, без доступа к самой
цепочке XMR (которая скрыта by design — см. README.md).

Идея: в цепочку Monero нельзя заглянуть напрямую, но крупная конвертация
фиат/крипта -> XMR на бирже иногда заметна снаружи — рынок XMR тонкий, и
всплеск объёма (а иногда и цены) в день/следующие несколько дней после
предполагаемого обналичивания — это слабый, но реальный косвенный сигнал.

Это НЕ доказательство и НЕ идентификация конкретной транзакции — это
статистическая аномалия, которая говорит "в этот период что-то крупное могло
зайти в рынок XMR", не более. Работает только для действительно крупных сумм
(от сотен тысяч долларов) — рынок слишком велик для рядовых переводов.

Источник данных: публичный API CoinGecko (без ключа, дневные точки).
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass

import requests

COINGECKO_URL = "https://api.coingecko.com/api/v3/coins/monero/market_chart/range"

_cache: dict[tuple[int, int], list[dict]] = {}


@dataclass
class Anomaly:
    date: str
    price_usd: float
    volume_usd: float
    price_zscore: float
    volume_zscore: float

    @property
    def notable(self) -> bool:
        return abs(self.price_zscore) >= 2 or self.volume_zscore >= 2


def fetch_xmr_daily(from_ts: int, to_ts: int) -> list[dict]:
    """Дневные цена/объём XMR за период [from_ts, to_ts] (unix seconds).
    Кэшируется по дням и повторяет запрос с задержкой при 429 — бесплатный
    тариф CoinGecko быстро ловит rate-limit при массовой проверке кандидатов."""
    key = (from_ts // 86400, to_ts // 86400)
    if key in _cache:
        return _cache[key]

    data = None
    for attempt in range(5):
        resp = requests.get(
            COINGECKO_URL,
            params={"vs_currency": "usd", "from": from_ts, "to": to_ts},
            timeout=20,
        )
        if resp.status_code == 429:
            time.sleep(2 ** attempt * 5)
            continue
        resp.raise_for_status()
        data = resp.json()
        break
    if data is None:
        print("  (CoinGecko rate-limit — пропускаю эту проверку)")
        _cache[key] = []
        return []
    prices = {int(p[0] // 1000 // 86400): p[1] for p in data.get("prices", [])}
    volumes = {int(v[0] // 1000 // 86400): v[1] for v in data.get("total_volumes", [])}
    days = sorted(set(prices) | set(volumes))
    series = [
        {"day": d, "date": time.strftime("%Y-%m-%d", time.gmtime(d * 86400)),
         "price_usd": prices.get(d), "volume_usd": volumes.get(d)}
        for d in days
    ]
    _cache[key] = series
    time.sleep(1.5)  # вежливая пауза между запросами к бесплатному API
    return series


def check_event_for_anomaly(
    event_timestamp: int, baseline_days: int = 30, lookahead_days: int = 5,
) -> list[Anomaly]:
    """
    Смотрим на цену/объём XMR baseline_days ДО события (это "нормальный" фон,
    ещё не тронутый предполагаемым обналичиванием) и сравниваем с каждым днём
    в течение lookahead_days ПОСЛЕ события (сколько-то дней даём бирже на
    обработку конвертации).
    """
    day0 = event_timestamp // 86400
    series = fetch_xmr_daily(
        (day0 - baseline_days) * 86400, (day0 + lookahead_days + 1) * 86400,
    )
    baseline = [d for d in series if d["day"] < day0 and d["price_usd"] is not None]
    if len(baseline) < 5:
        return []

    price_base = [d["price_usd"] for d in baseline]
    vol_base = [d["volume_usd"] for d in baseline if d["volume_usd"] is not None]
    p_mean, p_std = statistics.mean(price_base), statistics.pstdev(price_base) or 1e-9
    v_mean, v_std = statistics.mean(vol_base), statistics.pstdev(vol_base) or 1e-9

    anomalies = []
    for d in series:
        if d["day"] < day0 or d["price_usd"] is None:
            continue
        pz = (d["price_usd"] - p_mean) / p_std
        vz = (d["volume_usd"] - v_mean) / v_std if d["volume_usd"] is not None else 0.0
        anomalies.append(Anomaly(d["date"], d["price_usd"], d["volume_usd"] or 0.0, pz, vz))
    return anomalies


def summarize(event_timestamp: int, event_label: str = "") -> None:
    print(f"\n=== {event_label or 'событие'} ({time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(event_timestamp))}) ===")
    anomalies = check_event_for_anomaly(event_timestamp)
    if not anomalies:
        print("  Недостаточно данных для сравнения.")
        return
    for a in anomalies:
        flag = "  <-- АНОМАЛИЯ (слабый сигнал)" if a.notable else ""
        print(f"  {a.date}  цена ${a.price_usd:,.2f} (z={a.price_zscore:+.2f})  "
              f"объём ${a.volume_usd:,.0f} (z={a.volume_zscore:+.2f}){flag}")
    if not any(a.notable for a in anomalies):
        print("  Заметных отклонений в последующие дни не найдено — "
              "конвертация (если была) не крупная относительно рынка, "
              "либо растянута во времени малыми частями.")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Проверить, был ли заметный всплеск цены/объёма XMR после указанной даты")
    ap.add_argument("--timestamp", type=int, required=True, help="unix timestamp предполагаемого обналичивания")
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    summarize(args.timestamp, args.label)
