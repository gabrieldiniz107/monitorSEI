"""Recria os rascunhos de e-mail que nunca nasceram (incidente 02/10–14/12/2026).

Contexto. O rascunho ia por um fluxo do Power Automate cuja conexão Office 365 (login
delegado do juridico@) foi revogada em 02/10/2026 17:54 UTC. O gatilho HTTP responde 202
antes de agir, então toda tratativa desde então logou "✓ rascunho criado" e criou o card —
mas o e-mail ao cliente nunca chegou à caixa do Jurídico. O código já foi corrigido (Graph
app-only, `rascunho.criar`); este script refaz os que se perderam.

NÃO acessa o SEI e NÃO dá ciência. Insumos, todos já na VPS:
  - ofício + anexos: os MESMOS bytes que foram para o rascunho, em `state/dossies/<doc_id>/`;
  - texto do ofício (para o resumo): `tratadas.oficio_texto`;
  - prazo: `tratadas.data_limite`/`prazo_dias`/`prazo_unidade`;
  - destinatários: e-mails ATUAIS do cliente no SharePoint.
O resumo é gerado de novo pelo LLM (o original não foi guardado). O tipo da resposta
("Defesa Preliminar", "Resposta a Requerimento…") também não foi guardado — o e-mail diz
só "prazo de resposta".

Idempotente: cada doc_id recriado é gravado em `state/rascunhos_recriados.json` e não é
refeito numa segunda execução.

Uso (na VPS, dentro do container):
    docker compose run --rm sei-monitor python recriar_rascunhos.py            # ensaio
    docker compose run --rm sei-monitor python recriar_rascunhos.py --aplicar
    ... --doc-id 16703803,16704604   # só esses
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime

from seibot import dossie, rascunho, resumo
from seibot.clientes import SharePointClientes
from seibot.config import load_config
from seibot.processo import Prazo, extrair_texto_oficio

def _nome_arquivo(base: str, num: str, ext: str = ".pdf") -> str:
    """Mesma convenção de `tratativa._nome_arquivo` (cópia local: o script roda também em
    imagens anteriores à versão que aceita `ext`)."""
    s = re.sub(r"[^\w]+", "_", f"{base}_{num}", flags=re.U).strip("_")
    return (s or f"doc_{num}") + ext


# TokensValidFrom da conexão revogada (erro AADSTS50173 no histórico do fluxo).
CORTE_UTC = "2026-10-02 17:54"


def _prazo(row) -> Prazo | None:
    if not row["data_limite"]:
        return None
    if row["prazo_dias"]:
        return Prazo(tipo="prazo de resposta", dias=int(row["prazo_dias"]),
                     data_limite=row["data_limite"],
                     unidade=row["prazo_unidade"] or "dias")
    return None


def _linha_prazo_sem_dias(data_limite: str) -> str:
    return f"<p><b>Prazo:</b> resposta até <b>{data_limite}</b>.</p>"


def _situacao(data_limite: str) -> str:
    if not data_limite:
        return "sem prazo"
    d = datetime.strptime(data_limite, "%d/%m/%Y").date()
    falta = (d - date.today()).days
    return f"VENCIDO há {-falta}d" if falta < 0 else f"vence em {falta}d"


def _arquivos(cfg, row) -> tuple[list[tuple[str, bytes]], list[str], str]:
    """Devolve ([(nome, bytes)] com o ofício primeiro, [descrição dos anexos p/ o resumo],
    descrição do ofício tirada do nome do arquivo — "0-Ofício 507 (16462172).pdf").

    A descrição vem do arquivo porque `marcar_tratado` só grava `oficio_desc` quando há
    prazo: nas tratativas sem prazo a coluna ficou vazia.
    Os nomes voltam à convenção do rascunho original (`_nome_arquivo`), não a da pasta."""
    pasta = dossie.pasta(cfg.seen_db_path, row["doc_id"])
    oficio, anexos, descr, desc_oficio = None, [], [], ""
    for nome in sorted(os.listdir(pasta), key=lambda n: int(n.split("-", 1)[0])):
        with open(os.path.join(pasta, nome), "rb") as f:
            conteudo = f.read()
        if nome.startswith("0-"):
            oficio = (_nome_arquivo("Oficio", row["doc_id"]), conteudo)
            desc_oficio = re.sub(r"\s*\(\d+\)$", "", nome[2:-4]).strip()
            continue
        base, ext = os.path.splitext(nome)   # planilha vem .xlsx (ver processo.baixar_anexo)
        m = re.match(r"^\d+-(\d+)_(.*)$", base)
        num, tipo = (m.group(1), m.group(2)) if m else ("", base)
        anexos.append((_nome_arquivo(tipo, num, ext or ".pdf"), conteudo))
        descr.append(f"{tipo} (SEI nº {num})")
    if oficio is None:
        raise RuntimeError(f"ofício ausente em {pasta}")
    return [oficio] + anexos, descr, desc_oficio


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true", help="cria os rascunhos de verdade")
    ap.add_argument("--doc-id", default="", help="lista separada por vírgula (padrão: todos)")
    ap.add_argument("--desde", default=CORTE_UTC, help="tratado_em UTC mínimo")
    args = ap.parse_args()

    cfg = load_config()
    feitos_path = os.path.join(os.path.dirname(cfg.seen_db_path) or ".",
                               "rascunhos_recriados.json")
    feitos = json.load(open(feitos_path)) if os.path.exists(feitos_path) else {}
    alvo = {d.strip() for d in args.doc_id.split(",") if d.strip()}

    base = dossie.base_de(cfg.seen_db_path)
    com_dossie = {d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))}

    with closing(sqlite3.connect(cfg.seen_db_path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """SELECT * FROM tratadas t
               WHERE tratado_em = (SELECT MIN(tratado_em) FROM tratadas WHERE doc_id = t.doc_id)
                 AND tratado_em >= ? AND COALESCE(grupo_tipo, 'individual') = 'individual'
               GROUP BY doc_id ORDER BY tratado_em""", (args.desde,)).fetchall()
    rows = [r for r in rows if r["doc_id"] in com_dossie and (not alvo or r["doc_id"] in alvo)]

    clientes = SharePointClientes(log=lambda *a: None)
    modo = "APLICAR" if args.aplicar else "ENSAIO (nada é criado)"
    print(f"===== recriar rascunhos — {modo}: {len(rows)} ofício(s) desde {args.desde} UTC =====")
    criados = falhas = pulados = 0
    for r in rows:
        rotulo = f"{r['tratado_em'][:10]} {r['processo']} ({r['doc_id']})"
        if r["doc_id"] in feitos:
            print(f"   = já recriado em {feitos[r['doc_id']]['em']}: {rotulo}")
            pulados += 1
            continue
        try:
            todos, descr, desc_arq = _arquivos(cfg, r)
            oficio_desc = r["oficio_desc"] or desc_arq
            if not oficio_desc:
                raise RuntimeError("descrição do ofício indisponível")
            # sem prazo, `oficio_texto` também não foi gravado: extrai do PDF guardado
            texto = r["oficio_texto"] or extrair_texto_oficio(todos[0][1])
            emails = clientes.emails(r["cnpj"]) if r["cnpj"] else []
            fonte = "banco" if r["oficio_texto"] else "PDF"
            print(f"→ {rotulo} | {oficio_desc} | {r['empresa']} | {_situacao(r['data_limite'])}\n"
                  f"   {len(todos)} arquivo(s) | texto ({fonte}): {len(texto.strip())} car."
                  f" | para: {', '.join(emails) or '(sem e-mail)'}")
            if not args.aplicar:
                continue
            if len(texto.strip()) < 200:
                raise RuntimeError("texto do ofício vazio/curto demais — resumo impossível")
            resumo_txt = resumo.resumir(texto, cfg, anexos=descr or None)
            prazo = _prazo(r)
            corpo = rascunho.montar_corpo_html(r["empresa"], r["processo"], oficio_desc,
                                               r["doc_id"], resumo_txt, prazo,
                                               tem_anexos=len(todos) > 1)
            if prazo is None and r["data_limite"]:
                corpo = corpo.replace("<p>Segue em anexo",
                                      _linha_prazo_sem_dias(r["data_limite"]) + "\n<p>Segue em anexo", 1)
            assunto = rascunho.montar_assunto(oficio_desc, r["doc_id"], r["processo"])
            msg = rascunho.montar_mensagem_graph(emails, assunto, corpo, todos)
            rid = rascunho.criar(cfg, clientes, msg)
            feitos[r["doc_id"]] = {"em": datetime.now().isoformat(timespec="seconds"),
                                   "processo": r["processo"], "rascunho_id": rid}
            with open(feitos_path, "w") as f:
                json.dump(feitos, f, ensure_ascii=False, indent=1)
            print("   ✓ rascunho criado")
            criados += 1
        except Exception as e:  # noqa: BLE001 — segue para os próximos
            print(f"   ✗ falhou: {e}")
            falhas += 1
    print(json.dumps({"ofícios": len(rows), "criados": criados, "falhas": falhas,
                      "já_recriados": pulados}, ensure_ascii=False))


if __name__ == "__main__":
    main()
