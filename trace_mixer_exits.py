"""
Единая точка входа: проверить адрес (или весь известный граф расследования) на
предмет двух путей ухода в приватность — Tornado Cash (прямое взаимодействие
с пулами, ончейн-факт) и приблизительный офчейн-сигнал по Monero (см.
monero_price_correlation.py — это не факт, а слабая статистическая зацепка).

Использование:
    python trace_mixer_exits.py --address 0x4b742ad5Ca91969e82AeFB80072AE59121a3d72A
    python trace_mixer_exits.py --address 0x... --known-graph addr1,addr2,...
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "etherscan-client"))
from etherscan_client import EtherscanClient  # noqa: E402
from monero_price_correlation import summarize as xmr_summarize  # noqa: E402

TORNADO_POOLS = {
    "0x12d66f87a04a9e220743712ce6d9bb1b5616b8fc": "TC 0.1 ETH",
    "0x47ce0c6ed5b0ce3d3a51fdb1c52dc66a7c3c2936": "TC 1 ETH",
    "0x910cbd523d972eb0a6f4cae4618ad62622b39dbf": "TC 10 ETH",
    "0xa160cdab225685da1d56aa342ad8841c3b53f291": "TC 100 ETH",
    "0xd4b88df4d29f5cedd6857912842cff3b20c8cfa3": "TC 100 DAI",
    "0xfd8610d20aa15b7b2e3be39b396a1bc3516c7144": "TC 1000 DAI",
    "0x07687e702b410fa43f4cb4af7fa097918ffd2730": "TC 10000 DAI",
    "0x23773e65ed146a459791799d01336db287f25334": "TC 100000 DAI",
}

STABLECOINS = {"USDT", "USDC", "DAI", "BUSD", "TUSD", "USDP"}


def check_tornado(client: EtherscanClient, address: str) -> list[dict]:
    """Прямые ончейн-факты: адрес когда-либо слал/получал из известных пулов."""
    hits = []
    for tx in client.get_normal_transactions(address, offset=1000) + client.get_erc20_transfers(address, offset=1000):
        f, t = tx["from"].lower(), tx["to"].lower()
        if f in TORNADO_POOLS or t in TORNADO_POOLS:
            pool = TORNADO_POOLS.get(f) or TORNADO_POOLS.get(t)
            hits.append({"hash": tx["hash"], "pool": pool, "timestamp": int(tx["timeStamp"])})
    return hits


def find_candidate_exits(
    client: EtherscanClient, address: str, known_graph: set[str], min_usd: float,
) -> list[dict]:
    """
    'Кандидат на выход из графа' — крупный перевод на адрес, которого нет в
    уже картированной цепочке расследования. Это точки, где стоит вручную
    проверить (Etherscan/Arkham label), не является ли получатель обменником
    без KYC, поддерживающим вывод в XMR — и заодно прогнать через ценовую
    эвристику Monero.
    """
    address = address.lower()
    candidates = []
    for tx in client.get_erc20_transfers(address, offset=1000):
        if tx["from"].lower() != address:
            continue
        to = tx["to"].lower()
        if to in known_graph or to in TORNADO_POOLS:
            continue
        symbol = tx.get("tokenSymbol", "")
        decimals = int(tx.get("tokenDecimal", 18) or 18)
        amount = int(tx["value"]) / 10**decimals
        usd = amount if symbol.upper() in STABLECOINS else None
        if usd is not None and usd >= min_usd:
            candidates.append({
                "hash": tx["hash"], "to": to, "amount": amount, "symbol": symbol,
                "usd_est": usd, "timestamp": int(tx["timeStamp"]),
            })
    return candidates


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", required=True)
    ap.add_argument("--known-graph", default="", help="через запятую — адреса, уже картированные в расследовании (не считать их 'выходом')")
    ap.add_argument("--min-usd", type=float, default=1000.0, help="порог для 'крупного' исходящего перевода-кандидата")
    ap.add_argument("--xmr-check-min-usd", type=float, default=50_000.0,
                     help="порог, ниже которого ценовая эвристика по XMR не запускается — "
                          "суточный объём рынка XMR ~$70-260M, суммы на порядки меньше "
                          "тонут в шуме и дают ложные 'аномалии' при проверке многих кандидатов")
    args = ap.parse_args()

    client = EtherscanClient()
    known_graph = {a.strip().lower() for a in args.known_graph.split(",") if a.strip()}

    print(f"Адрес: {args.address}\n")

    print("--- Tornado Cash: прямые взаимодействия ---")
    tc_hits = check_tornado(client, args.address)
    if tc_hits:
        for h in tc_hits:
            dt = time.strftime("%Y-%m-%d", time.gmtime(h["timestamp"]))
            print(f"  {dt}  {h['pool']}  tx={h['hash']}")
    else:
        print("  Не найдено.")

    print(f"\n--- Крупные исходящие переводы за пределы известного графа (>= ${args.min_usd:,.0f}) ---")
    candidates = find_candidate_exits(client, args.address, known_graph, args.min_usd)
    if not candidates:
        print("  Не найдено.")
        return
    for c in candidates:
        dt = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(c["timestamp"]))
        print(f"  {dt}  {c['amount']:,.2f} {c['symbol']} -> {c['to']}  tx={c['hash']}")
        print("  Проверьте вручную: не имеет ли адрес-получатель лейбл "
              "no-KYC обменника (Etherscan Name Tag / Arkham) с поддержкой XMR.")
        if c["usd_est"] < args.xmr_check_min_usd:
            print(f"  Сумма (${c['usd_est']:,.0f}) слишком мала относительно рынка XMR — "
                  f"ценовая эвристика не запускается (порог ${args.xmr_check_min_usd:,.0f}).")
            continue
        print("  Приблизительная офчейн-проверка по рынку Monero (слабый сигнал):")
        xmr_summarize(c["timestamp"], f"после перевода {c['hash'][:10]}...")


if __name__ == "__main__":
    main()
