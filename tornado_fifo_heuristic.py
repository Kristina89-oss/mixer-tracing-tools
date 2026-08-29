"""
Эвристики деанонимизации Tornado Cash: address-reuse, gas-price fingerprinting,
FIFO temporal-matching (см. README.md — методология и источники).

Тянет Deposit/Withdrawal события пула через Etherscan Logs API, затем сопоставляет
депозиты с выводами. Это статистическая эвристика, а не доказательство: FIFO
особенно ненадёжен для пулов с ливым/малым объёмом.

Использование:
    python tornado_fifo_heuristic.py --pool 0.1eth
    python tornado_fifo_heuristic.py --pool-address 0x12D66f87A04A9E220743712cE6d9bB1B5616B8Fc
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "etherscan-client"))
from etherscan_client import EtherscanClient  # noqa: E402

POOLS = {
    "0.1eth": "0x12D66f87A04A9E220743712cE6d9bB1B5616B8Fc",
    "1eth": "0x47CE0C6eD5B0Ce3d3A51fdb1C52DC66a7c3c2936",
    "10eth": "0x910Cbd523D972eb0a6f4cAe4618aD62622b39DbF",
    "100eth": "0xA160cdAB225685dA1d56aa342Ad8841c3b53f291",
    "100dai": "0xD4B88Df4D29F5CedD6857912842cff3b20C8Cfa3",
    "1000dai": "0xFD8610d20aA15b7B2E3Be39B396a1bC3516c7144",
    "10000dai": "0x07687e702b410Fa43f4cB4Af7FA097918ffD2730",
    "100000dai": "0x23773E65ed146A459791799d01336DB287f25334",
}


def fetch_logs(client: EtherscanClient, pool_address: str) -> list[dict]:
    logs = []
    page, offset = 1, 1000
    while True:
        batch = client.raw(
            "logs", "getLogs",
            address=pool_address, fromBlock=0, toBlock="latest",
            page=page, offset=offset,
        )
        if not batch:
            break
        logs.extend(batch)
        if len(batch) < offset:
            break
        page += 1
    return logs


def classify_logs(logs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Deposit event data = 64 bytes (leafIndex + timestamp). Withdrawal = 96 bytes
    (to + nullifierHash + fee). Раскладываем без нужды знать точный topic0."""
    deposits, withdrawals = [], []
    for log in logs:
        data_hex = log["data"][2:] if log["data"].startswith("0x") else log["data"]
        n_bytes = len(data_hex) // 2
        ts = int(log["timeStamp"], 16)
        entry = {
            "tx_hash": log["transactionHash"],
            "block": int(log["blockNumber"], 16),
            "timestamp": ts,
            "gas_price": int(log["gasPrice"], 16),
        }
        if n_bytes == 64:
            entry["commitment"] = log["topics"][1] if len(log["topics"]) > 1 else None
            deposits.append(entry)
        elif n_bytes == 96:
            entry["to"] = "0x" + data_hex[0:64][-40:]
            entry["relayer"] = log["topics"][1] if len(log["topics"]) > 1 else None
            withdrawals.append(entry)
    deposits.sort(key=lambda d: d["timestamp"])
    withdrawals.sort(key=lambda w: w["timestamp"])
    return deposits, withdrawals


def enrich_with_tx_details(client: EtherscanClient, events: list[dict]) -> None:
    """gasPrice уже приходит в самом логе (см. classify_logs); здесь добираем
    только 'from' — он нужен для address-reuse и не входит в лог события."""
    for e in events:
        tx = client.raw("proxy", "eth_getTransactionByHash", txhash=e["tx_hash"])
        if tx:
            e["from"] = tx.get("from", "").lower()


def heuristic_address_reuse(deposits: list[dict], withdrawals: list[dict]) -> list[tuple[dict, dict]]:
    dep_by_from = {}
    for d in deposits:
        dep_by_from.setdefault(d.get("from"), []).append(d)
    hits = []
    for w in withdrawals:
        wto = w.get("to")
        if wto in dep_by_from:
            for d in dep_by_from[wto]:
                hits.append((d, w))
    return hits


def heuristic_gas_fingerprint(deposits: list[dict], withdrawals: list[dict]) -> list[tuple[dict, dict]]:
    from collections import Counter
    all_prices = [d["gas_price"] for d in deposits] + [w["gas_price"] for w in withdrawals]
    common = {p for p, n in Counter(all_prices).items() if n > len(all_prices) * 0.1}
    dep_by_price = {}
    for d in deposits:
        if d["gas_price"] not in common:
            dep_by_price.setdefault(d["gas_price"], []).append(d)
    hits = []
    for w in withdrawals:
        if w["gas_price"] in dep_by_price:
            for d in dep_by_price[w["gas_price"]]:
                hits.append((d, w))
    return hits


def heuristic_fifo(deposits: list[dict], withdrawals: list[dict]) -> list[tuple[dict, dict]]:
    """Строго хронологическое сопоставление: каждый вывод забирает старейший ещё
    не потраченный депозит, случившийся раньше него по времени."""
    queue = list(deposits)
    pairs = []
    qi = 0
    for w in withdrawals:
        while qi < len(queue) and queue[qi]["timestamp"] > w["timestamp"]:
            qi += 1
        if qi < len(queue):
            pairs.append((queue[qi], w))
            qi += 1
    return pairs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", choices=POOLS.keys())
    ap.add_argument("--pool-address")
    args = ap.parse_args()
    pool_address = args.pool_address or POOLS.get(args.pool)
    if not pool_address:
        ap.error("Укажите --pool или --pool-address")

    client = EtherscanClient()
    print(f"Пул: {pool_address}")
    logs = fetch_logs(client, pool_address)
    print(f"Всего логов: {len(logs)}")

    deposits, withdrawals = classify_logs(logs)
    print(f"Депозитов: {len(deposits)} | Выводов: {len(withdrawals)}")

    print("Догружаю отправителей транзакций (from)...")
    enrich_with_tx_details(client, deposits)
    enrich_with_tx_details(client, withdrawals)

    reuse = heuristic_address_reuse(deposits, withdrawals)
    gas = heuristic_gas_fingerprint(deposits, withdrawals)
    fifo = heuristic_fifo(deposits, withdrawals)

    print(f"\nAddress-reuse совпадений: {len(reuse)}")
    for d, w in reuse[:10]:
        print(f"  depozit {d['tx_hash']} <-> withdraw {w['tx_hash']} (адрес {w['to']})")

    print(f"\nGas-fingerprint совпадений: {len(gas)}")
    for d, w in gas[:10]:
        print(f"  depozit {d['tx_hash']} <-> withdraw {w['tx_hash']} (gasPrice {w['gas_price']})")

    print(f"\nFIFO-сопоставлений (эвристика, не факт): {len(fifo)}")
    for d, w in fifo[:10]:
        print(f"  depozit {d['tx_hash']} ({d['timestamp']}) <-> withdraw {w['tx_hash']} ({w['timestamp']})")


if __name__ == "__main__":
    main()
