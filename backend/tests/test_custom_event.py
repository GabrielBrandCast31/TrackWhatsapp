"""Evento personalizado nas regras de palavra-chave (campanha de WhatsApp).

    cd backend && PYTHONPATH=$PWD ./.venv/bin/python tests/test_custom_event.py
"""
import pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app.services import meta_capi
from app.services.rules import evaluate, event_name_error, is_custom_event

ok = fail = 0
def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1; print(f"  ok   {label}")
    else:
        fail += 1; print(f"  FAIL {label} {extra}")

print("validacao do nome")
check("evento padrao vale", event_name_error("Purchase") is None)
check("objetivo vale", event_name_error("__objective__") is None)
check("personalizado vale", event_name_error("AgendamentoConfirmado") is None)
check("com underline e numero", event_name_error("Lead_Quente2") is None)
check("vazio recusa", event_name_error("  ") is not None)
check("espaco recusa", event_name_error("Agendamento Confirmado") is not None)
check("acento recusa", event_name_error("Reunião") is not None)
check("comeca com numero recusa", event_name_error("1Lead") is not None)
check("sentinela inventado recusa", event_name_error("__qualquer") is not None)
check("mais de 50 recusa", event_name_error("A" * 51) is not None)
check("is_custom", is_custom_event("AgendamentoConfirmado") and not is_custom_event("Lead"))

print("disparo")
r = evaluate({"event_name": "AgendamentoConfirmado", "keyword": "horario confirmado", "match_mode": "broad",
              "direction": "attendant", "active": True}, "Seu horário está confirmado!", "attendant")
check("regra com evento personalizado dispara", r["fires"] and r["event_name"] == "AgendamentoConfirmado", r)

p = meta_capi.build_payload(event_name="AgendamentoConfirmado", event_id="x", ctwa_clid="ARA1",
                            phone="5511999999999", waba_id="123")
ev = p["data"][0]
check("nome vai como esta", ev["event_name"] == "AgendamentoConfirmado", ev)
check("segue business_messaging", ev["action_source"] == "business_messaging" and ev["user_data"]["ctwa_clid"] == "ARA1")

print(f"\n{ok} ok, {fail} falha(s)")
sys.exit(1 if fail else 0)
