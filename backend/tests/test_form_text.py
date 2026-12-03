"""Formulario a partir das perguntas em texto: leitura por regra (sem IA) e a
rota /api/forms/ai-from-text. Sem rede:

    cd backend && ./.venv/bin/python tests/test_form_text.py
"""
import asyncio, os, pathlib, sys, tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{pathlib.Path(tempfile.mkdtemp()) / 'form_text.db'}"
os.environ["JWT_SECRET"] = "teste"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin-senha-forte"
os.environ["GEMINI_API_KEY"] = ""

from httpx import ASGITransport, AsyncClient

from app import auth, form_text
from app.db import SessionLocal, init_db
from app.main import app

ok = fail = 0


def check(label, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ok   {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {extra}")


TEXTO = """
Título: Diagnóstico gratuito de marketing
1. Qual o seu nome?
2. Qual o seu faturamento mensal?
- Até R$ 10 mil
- R$ 10 a 50 mil
- Acima de R$ 50 mil
3. Quais serviços te interessam? (marque quantos quiser)
[ ] Tráfego pago  [ ] Social media  [ ] Site
4. Qual o seu Instagram? (opcional)
5. Qual seu e-mail?
6. Quantos funcionários você tem?
7. Conte um pouco sobre o seu negócio
8. Como nos conheceu? (Instagram / Google / Indicação)
9. Qual a sua cidade? Opções: BH, Contagem, Betim
10. Dê uma nota de 1 a 5 para o seu marketing atual
"""


def parser():
    print("leitura por regra")
    r = form_text.parse_questions(TEXTO)
    f = r["fields"]
    check("titulo vira headline, nao pergunta", r["headline"] == "Diagnóstico gratuito de marketing", r["headline"])
    check("10 perguntas", len(f) == 10, len(f))
    check("numeracao sai do texto", f[0]["label"] == "Qual o seu nome?", f[0]["label"])
    check("faturamento: escolha unica com 3 opcoes",
          f[1]["type"] == "choice" and len(f[1]["options"]) == 3, f[1])
    check("servicos: multipla, dica removida",
          f[2]["type"] == "multi" and f[2]["options"] == ["Tráfego pago", "Social media", "Site"]
          and "marque" not in f[2]["label"], f[2])
    check("instagram: url opcional", f[3]["type"] == "url" and f[3]["required"] is False
          and "opcional" not in f[3]["label"], f[3])
    check("e-mail", f[4]["type"] == "email", f[4])
    check("quantos -> numero", f[5]["type"] == "number", f[5])
    check("conte -> texto longo", f[6]["type"] == "textarea", f[6])
    check("opcoes entre parenteses", f[7]["type"] == "choice"
          and f[7]["options"] == ["Instagram", "Google", "Indicação"]
          and f[7]["label"] == "Como nos conheceu?", f[7])
    check("opcoes depois de 'Opções:'", f[8]["options"] == ["BH", "Contagem", "Betim"], f[8])
    check("nota -> rating", f[9]["type"] == "rating", f[9])

    longa = form_text.parse_questions("Qual seu estado?\n" + "\n".join(f"- UF{i}" for i in range(9)))
    check("mais de 6 opcoes -> lista suspensa", longa["fields"][0]["type"] == "select", longa)

    sem = form_text.ensure_contact(form_text.parse_questions("Qual o seu objetivo?")["fields"])
    check("sem nome: entra no comeco", sem[0]["placeholder"] == "Seu nome", sem[0])
    check("sem WhatsApp: entra no fim", sem[-1]["type"] == "phone", sem[-1])
    com = form_text.ensure_contact([{"label": "Seu nome", "type": "text"}, {"label": "Celular", "type": "phone"}])
    check("com nome e telefone: nada a acrescentar", len(com) == 2, com)
    chamar = form_text.ensure_contact([{"label": "Como posso te chamar?", "type": "text"}])
    check("'como te chamar' conta como nome", len(chamar) == 2 and chamar[0]["label"] == "Como posso te chamar?", chamar)
    check("texto vazio -> nada", form_text.parse_questions("  \n \n")["fields"] == [])

    q = form_text.parse_questions("Tem orçamento?\n- Sim\n- Ainda não (desqualifica)\n"
                                  "Tem CNPJ? (Sim / Não ❌)")["fields"]
    check("opção com (desqualifica)", q[0]["options"] == ["Sim", "Ainda não"] and q[0]["disqualify"] == ["Ainda não"], q[0])
    check("opção inline com ❌", q[1]["options"] == ["Sim", "Não"] and q[1]["disqualify"] == ["Não"], q[1])
    ia = form_text.carry_disqualify([{"label": "Tem orçamento?", "type": "choice", "options": ["Sim", "Ainda não"]},
                                     {"label": "CNPJ", "type": "choice", "options": ["Sim", "Não ⛔"]}], q)
    check("IA perdeu a marca: vale a leitura por regra",
          ia[0]["disqualify"] == ["Ainda não"] and ia[1]["options"] == ["Sim", "Não"] and ia[1]["disqualify"] == ["Não"], ia)


async def rota():
    print("rota /api/forms/ai-from-text")
    await init_db()
    async with SessionLocal() as s:
        await auth.ensure_bootstrap_user(s)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        r = await http.post("/api/auth/login", json={"username": "admin", "password": "admin-senha-forte"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await http.post("/api/forms/ai-from-text", json={"text": TEXTO}, headers=h)
        check("200", r.status_code == 200, r.text[:200])
        d = r.json()
        check("sem IA cai na regra", d["source"] == "modelo", d.get("source"))
        check("framework 'texto'", d["framework"] == "texto" and d["framework_name"] == "Suas perguntas")
        check("headline do Título:", d["headline"] == "Diagnóstico gratuito de marketing", d["headline"])
        check("WhatsApp acrescentado no fim", d["fields"][-1]["type"] == "phone", d["fields"][-1])
        check("ids sequenciais", [f["id"] for f in d["fields"]] == [f"q{i + 1}" for i in range(len(d["fields"]))])
        check("11 campos (10 + WhatsApp)", len(d["fields"]) == 11, len(d["fields"]))

        r = await http.post("/api/forms/ai-from-text", json={"text": TEXTO, "content_screens": True}, headers=h)
        check("aceita content_screens", r.status_code == 200, r.text[:200])
        check("sem IA nao inventa tela de conteudo",
              all(f["type"] != "info" for f in r.json()["fields"]))

        r = await http.post("/api/forms/ai-generate", json={"framework": "bant", "content_screens": False}, headers=h)
        check("metodo aceita content_screens=false", r.status_code == 200, r.text[:200])
        check("metodo sem jornada: so perguntas",
              all(f["type"] != "info" for f in r.json()["fields"]))

        r = await http.post("/api/forms/ai-from-text", json={"text": "   "}, headers=h)
        check("texto vazio -> 400", r.status_code == 400, r.status_code)

        r = await http.post("/api/forms/ai-from-text", json={"text": "Qual seu nome?"})
        check("sem login -> 401", r.status_code == 401, r.status_code)


def main():
    parser()
    asyncio.run(rota())
    print(f"\n{ok} ok, {fail} falha(s)")
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
