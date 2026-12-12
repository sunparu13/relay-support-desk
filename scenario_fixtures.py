"""Explicit fixtures for automated replays only. Never imported by the application."""
from support_tools import Article, Incident
from ticket_service import TicketInput


def seed_catalog(store):
    store.publish(Incident(id="INC-482", service="Workspace", topic="login",
                           summary="Intermittent sign-in failures"))
    store.publish(Article(id="KB-218", service="Analytics", topic="login",
                          title="Login sign in log in Anmeldung anmelden einloggen",
                          approved=True, steps=["clear cache", "reset password"]))


def seed_investigation_catalog(store):
    seed_catalog(store)
    for code, component in [("AZ-401", "Dashboard"), ("AZ-402", "Export")]:
        store.publish(Incident(id="INC-" + code, service="Analytics", topic="availability",
                               error_code=code, summary=component + " unavailable"))
    store.publish(Article(id="KB-301", service="Analytics", topic="billing", approved=True,
                          title="Invoice refund and duplicate charges Rechnung Erstattung",
                          steps=["Check the invoice number and contact Billing"]))
    store.publish(Article(id="KB-302", service="Analytics", topic="product", approved=True,
                          title="Export feature CSV Funktion", steps=["Check export permissions"]))
    store.publish(Article(id="KB-303", service="Analytics", topic="billing", approved=False,
                          title="Bank transfer payment", steps=["Unpublished draft"]))


def seed_examples(service):
    seed_catalog(service.store)
    examples = [
        ("26464", "Analytics dashboard improvements", "Please add real-time reports and predictive models.", "Analytics", "en"),
        ("15115", "Unexpected renewal charges", "I found a billing discrepancy after my subscription renewed. Could you investigate?", "", "en"),
        ("11483", "Anmeldung nicht möglich", "Ich kann mich nicht mehr anmelden. Ich habe den Cache geleert und das Passwort zurückgesetzt.", "", "de"),
        ("11482", "Sign-in fails after password reset", "I cannot sign in. I already cleared the cache and reset my password.", "Analytics", "en"),
        ("11481", "Occasional login problems", "The user has reported occasional login difficulties. This might be due to server overload. The customer has already attempted clearing their browser cache and resetting their password, but the issue remains unresolved. Assistance is needed to address this problem.", "Workspace", "en"),
    ]
    for ticket_id, subject, body, product, language in examples:
        service.create(TicketInput(subject=subject, body=body, service=product, language=language), ticket_id)
