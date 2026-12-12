"""Cost-free routing policy. The rules are testable hypotheses, not learned thresholds."""
import re

from support_tools import attempted_steps, topics_for


def select_route(ticket):
    requested = ticket["requested_mode"]
    if requested != "auto":
        return requested, "Explicit mode selection."

    text = ticket["subject"] + "\n" + ticket["body"]
    topics = topics_for(text)
    attempts = attempted_steps(text)
    recurring = re.search(
        r"\b(still (?:fails?|broken|cannot|unable)|keeps? failing|after (?:the |an )?(?:update|deployment)|"
        r"trotzdem|weiterhin|immer noch|nach (?:dem |einem )?update)\b", text, re.I)
    if not ticket["service"] and ("login" in topics or "availability" in topics):
        return "baseline", "Ask for the affected service before investigating."
    if ticket["service"]:
        if len(topics) > 1:
            return "agent", "Investigate multiple reported topics — " + ", ".join(topics) + "."
        if topics and (len(attempts) >= 2 or recurring and attempts):
            return "agent", "Prior troubleshooting failed. Check incident and guide evidence."
        if "availability" in topics and recurring:
            return "agent", "Availability changed after an update or remains impaired."

    if not topics:
        return "workflow", "No clear topic. Use model classification."
    if len(topics) > 1 or attempts or recurring or len(text.split()) > 45:
        return "workflow", "Interpret additional context before following the fixed playbook."
    if re.search(r"\b(urgent|critical|all users|everyone|dringend|kritisch|alle nutzer|alle benutzer)\b", text, re.I):
        return "workflow", "Assess impact and priority before routing."
    return "baseline", "Short single-topic request with no investigation signal."
