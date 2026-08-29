"""
"Внешние признаки" для Monero: единственный практический способ хоть
как-то зацепиться за XMR-адрес без view-key — это НЕ блокчейн (там просто
нечего смотреть публично: ни баланс, ни факт получения средств не видны
без приватного ключа просмотра), а факт **повторного появления самой строки
адреса** в открытых источниках — форумах, репортах о мошенничестве,
пастбинах, соцсетях, утечках баз данных.

Логика: если человек/схема использует один и тот же XMR-адрес больше одного
раза (частая ошибка OPSEC — заводить новый адрес лень), то любой контекст,
в котором этот адрес всплывает публично, становится зацепкой: другая жертва
той же схемы, форумный пост с реквизитами, donation-адрес проекта и т.д.

Два канала:
1. Chainabuse — API не поддерживает XMR как chain-тег (проверено), но
   принимает произвольную строку в параметре address и ищет по ней в тексте
   репортов вне зависимости от сети — т.е. реально работает и для Monero.
2. Публичный веб-поиск (DuckDuckGo HTML, без ключа) — ищет точную строку
   адреса, чтобы найти форумы/пастбины/страницы, где он засветился.
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).parent.parent / "chainabuse-client"))
from chainabuse_client import ChainabuseClient, ChainabuseError  # noqa: E402

DDG_URL = "https://html.duckduckgo.com/html/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def check_chainabuse(address: str) -> dict:
    client = ChainabuseClient()
    try:
        return client.screen_address(address)
    except ChainabuseError as e:
        return {"count": 0, "reports": [], "error": str(e)}


def web_search(query: str, max_results: int = 10) -> list[dict]:
    resp = requests.post(
        DDG_URL, data={"q": query}, headers={"User-Agent": UA}, timeout=20,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    results = []
    for item in soup.select(".result")[:max_results]:
        title_el = item.select_one(".result__a")
        snippet_el = item.select_one(".result__snippet")
        if not title_el:
            continue
        href = title_el.get("href", "")
        # DDG заворачивает внешние ссылки в редирект вида //duckduckgo.com/l/?uddg=<encoded>
        m = re.search(r"uddg=([^&]+)", href)
        if m:
            from urllib.parse import unquote
            href = unquote(m.group(1))
        results.append({
            "title": title_el.get_text(strip=True),
            "url": href,
            "snippet": snippet_el.get_text(strip=True) if snippet_el else "",
        })
    return results


def check_web_exposure(address: str) -> list[dict]:
    hits = web_search(f'"{address}"')
    time.sleep(2)  # вежливая пауза, DDG банит частые автоматические запросы
    return hits


def investigate(address: str) -> None:
    print(f"=== Проверка внешней экспозиции адреса: {address} ===\n")

    print("--- Chainabuse (репорты о мошенничестве, поиск по тексту) ---")
    ca = check_chainabuse(address)
    if ca.get("error"):
        print(f"  Ошибка запроса: {ca['error']}")
    elif ca["count"]:
        print(f"  Найдено репортов: {ca['count']}")
        for r in ca["reports"]:
            print(f"    [{r['scamCategory']}] id={r['id']} создан {r['createdAt']} trusted={r['trusted']}")
    else:
        print("  Репортов не найдено.")

    print("\n--- Публичный веб-поиск точной строки адреса ---")
    hits = check_web_exposure(address)
    if not hits:
        print("  Публичных упоминаний не найдено (или адрес нигде не засветился).")
    else:
        print(f"  Найдено страниц: {len(hits)}")
        for h in hits:
            print(f"    {h['title']}")
            print(f"    {h['url']}")
            if h["snippet"]:
                print(f"    ...{h['snippet'][:150]}...")
            print()

    print("--- Итог ---")
    total_hits = ca.get("count", 0) + len(hits)
    if total_hits == 0:
        print("  Адрес нигде публично не засветился — либо использован один раз "
              "(хорошая гигиена со стороны владельца), либо просто ещё не попадал "
              "в индексируемые источники. Отсутствие следов НЕ означает непричастность.")
    else:
        print("  Есть внешние следы — см. выше. Это зацепки для дальнейшего "
              "ручного расследования (кто и в каком контексте публиковал адрес), "
              "а не прямое доказательство личности.")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Проверить XMR-адрес на публичную засветку (Chainabuse + веб-поиск)")
    ap.add_argument("address")
    args = ap.parse_args()
    investigate(args.address)
