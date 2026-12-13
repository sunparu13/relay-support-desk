"""Run only on synthetic data. Review runs/repair_v2.json before publishing."""
import json
from pathlib import Path

from chat_model import ChatModel, GEMINI_URL
from export_repair import resolve

SOURCE = """Order;Region;Channel;Net EUR
00071;München;Online;1.240,50
00072;Berlin;Retail;803,25
00073;München;Retail;-120,00
00074;Berlin;Online;46,75
"""
CASES = {
    "finance": "Excel puts everything in one column. Keep the order numbers intact, make Net EUR numeric and give Finance the total per region. Include the Microsoft import reference.",
    "audit": "Same export, different need. Our auditors need every field including amounts preserved exactly as text, in separate Excel columns. No totals.",
    "sales": "Für den Vertrieb brauche ich die Summe von Net EUR pro Verkaufskanal statt pro Region. Bitte alle Bestellnummern mit führenden Nullen beibehalten.",
}


if __name__ == "__main__":
    model = ChatModel()
    if model.url != GEMINI_URL + "/chat/completions":
        raise ValueError("Clear custom chat settings")
    results = {}
    path = Path("runs/repair_v2.json")
    path.parent.mkdir(exist_ok=True)
    for name, request in CASES.items():
        result = resolve(SOURCE, request, model)
        print(name, result.get("group"), result.get("totals"), len(result["calls"]),
              [h["action"]["tool"] for h in result["history"]], flush=True)
        for entry in result["history"]:
            entry["result"].pop("excerpt", None)
        results[name] = {"request": request, **result}
        path.write_text(json.dumps({"source": SOURCE, "cases": results}, ensure_ascii=False, indent=2) + "\n")
