"""Fase 2 / Increment 4 — montagem e envio do rascunho de e-mail ao cliente.

O bot monta a mensagem no formato do Microsoft Graph (assunto, corpo HTML, destinatários
e anexos em base64) e faz POST no fluxo do Power Automate, que cria o RASCUNHO na caixa do
Jurídico (`juridico@`) para a equipe revisar e enviar. Partes puras são testáveis.
"""
from __future__ import annotations

import base64
import html as _html
import json
import urllib.request
from typing import Optional

from .processo import Prazo

_ODATA_ANEXO = "#microsoft.graph.fileAttachment"
_ASSINATURA = "Atenciosamente,<br><b>Departamento Jurídico — SCM Engenharia</b>"


def montar_assunto(oficio_desc: str, doc_id: str, processo: str) -> str:
    return f"Anatel — {oficio_desc} (SEI nº {doc_id}) — Processo {processo}"


def montar_corpo_html(
    empresa: str,
    processo: str,
    oficio_desc: str,
    doc_id: str,
    resumo: str,
    prazo: Optional[Prazo] = None,
    tem_anexos: bool = False,
) -> str:
    e = _html.escape
    linhas = [
        f"<p>Prezados(as), {e(empresa)},</p>",
        f"<p>A Anatel emitiu, no processo {e(processo)}, o {e(oficio_desc)} "
        f"(SEI nº {e(doc_id)}), cujo teor resumimos abaixo:</p>",
        f"<p>{e(resumo)}</p>",
    ]
    if prazo is not None:
        linhas.append(
            f"<p><b>Prazo:</b> resposta até <b>{e(prazo.data_limite)}</b> "
            f"({e(prazo.tipo)}, {prazo.dias} {e(prazo.unidade)}).</p>"
        )
    docs = "o ofício e os documentos relacionados" if tem_anexos else "o ofício"
    linhas.append(
        f"<p>Segue em anexo {docs}. Ficamos à disposição para orientá-los quanto "
        "às providências.</p>"
    )
    linhas.append(f"<p>{_ASSINATURA}</p>")
    return "\n".join(linhas)


def _anexo_graph(nome: str, conteudo: bytes) -> dict:
    return {
        "@odata.type": _ODATA_ANEXO,
        "name": nome,
        "contentBytes": base64.b64encode(conteudo).decode("ascii"),
    }


def montar_mensagem_graph(
    destinatarios: list[str],
    assunto: str,
    corpo_html: str,
    anexos: Optional[list[tuple[str, bytes]]] = None,
) -> dict:
    """Mensagem no formato do Graph (POST /me/messages cria rascunho)."""
    msg = {
        "subject": assunto,
        "body": {"contentType": "HTML", "content": corpo_html},
        "toRecipients": [{"emailAddress": {"address": a}} for a in destinatarios if a],
    }
    if anexos:
        msg["attachments"] = [_anexo_graph(n, c) for n, c in anexos]
    return msg


def criar_rascunho(url: str, mensagem: dict, timeout: int = 30) -> None:
    """POST da mensagem ao fluxo do Power Automate (LEGADO — ver `criar`).

    ⚠️ O gatilho HTTP do fluxo responde 202 antes de criar o e-mail: um 2xx aqui NÃO prova
    que o rascunho nasceu. Só use com RASCUNHO_VIA=powerautomate, como retorno de emergência."""
    data = json.dumps(mensagem).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 300:
            corpo = resp.read().decode(errors="replace")
            raise RuntimeError(f"Webhook do rascunho retornou HTTP {resp.status}: {corpo}")


def criar(cfg, clientes, mensagem: dict) -> str:
    """Cria o rascunho pelo caminho configurado e devolve um identificador para o log.

    Padrão (`RASCUNHO_VIA=graph`): Graph app-only direto na caixa `RASCUNHO_CAIXA`, com o
    mesmo cliente do SharePoint (`clientes.graph`). Só devolve depois que o Exchange
    confirmou o id da mensagem — falha levanta, e a tratativa a trata como falha
    pós-ciência (alerta crítico), em vez de seguir dizendo "rascunho criado".
    """
    via = (getattr(cfg, "rascunho_via", "graph") or "graph").lower()
    if via == "powerautomate":
        if not cfg.powerautomate_rascunho_url:
            raise RuntimeError("POWERAUTOMATE_RASCUNHO_URL não configurado no .env")
        criar_rascunho(cfg.powerautomate_rascunho_url, mensagem)
        return "via Power Automate — sem confirmação"
    if via != "graph":
        raise RuntimeError(f"RASCUNHO_VIA inválido: {via!r} (use 'graph' ou 'powerautomate')")
    g = getattr(clientes, "graph", None) if clientes is not None else None
    if g is None:
        raise RuntimeError("rascunho via Graph exige o cliente do SharePoint (GRAPH_* no .env)")
    caixa = getattr(cfg, "rascunho_caixa", "") or "juridico@scmengenharia.com.br"
    return g.criar_rascunho(caixa, mensagem)["id"]
