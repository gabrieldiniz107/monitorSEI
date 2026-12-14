"""Rascunho via Graph app-only (incidente 14/12/2026: o fluxo do Power Automate respondia 202
e falhava depois, em silêncio, desde 02/10). O que importa travar: só há "sucesso" quando o
Exchange devolve o id; falha de anexo apaga o rascunho parcial e levanta."""
import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from seibot import graph, rascunho


def _g(handler):
    return graph.GraphSharePoint(token="tok", site_id="site",
                                 _http=httpx.Client(transport=httpx.MockTransport(handler)))


def _msg(*anexos):
    return rascunho.montar_mensagem_graph(["a@b.com"], "Assunto", "<p>x</p>", list(anexos))


def test_cria_mensagem_e_anexa_um_a_um():
    vistos = []

    def h(r):
        vistos.append((r.method, r.url.path, json.loads(r.content) if r.content else None))
        if r.url.path.endswith("/messages"):
            return httpx.Response(201, json={"id": "M1", "webLink": "https://x"})
        return httpx.Response(201, json={"id": "A"})

    out = _g(h).criar_rascunho("juridico@scm.com.br", _msg(("of.pdf", b"%PDF-1"), ("a.pdf", b"2")))
    assert out == {"id": "M1", "webLink": "https://x"}
    assert vistos[0][1] == "/v1.0/users/juridico@scm.com.br/messages"
    assert "attachments" not in vistos[0][2]          # mensagem vai sem anexos
    assert vistos[0][2]["toRecipients"] == [{"emailAddress": {"address": "a@b.com"}}]
    assert [v[1] for v in vistos[1:]] == ["/v1.0/users/juridico@scm.com.br/messages/M1/attachments"] * 2
    assert base64.b64decode(vistos[1][2]["contentBytes"]) == b"%PDF-1"


def test_anexo_grande_vai_por_sessao_de_upload_sem_bearer():
    grande = b"x" * (graph.GraphSharePoint._LIMITE_ANEXO_SIMPLES + 10)
    puts = []

    def h(r):
        if r.url.path.endswith("/messages"):
            return httpx.Response(201, json={"id": "M1"})
        if r.url.path.endswith("/createUploadSession"):
            assert json.loads(r.content)["AttachmentItem"]["size"] == len(grande)
            return httpx.Response(201, json={"uploadUrl": "https://upload.example/s1"})
        assert r.url.host == "upload.example"
        puts.append((r.headers["Content-Range"], "Authorization" in r.headers, len(r.content)))
        return httpx.Response(200, json={})

    _g(h).criar_rascunho("j@x", _msg(("big.pdf", grande)))
    assert [p[1] for p in puts] == [False, False]
    assert sum(p[2] for p in puts) == len(grande)
    assert puts[-1][0].endswith(f"/{len(grande)}")


def test_falha_no_anexo_apaga_rascunho_e_levanta():
    deletes = []

    def h(r):
        if r.method == "DELETE":
            deletes.append(r.url.path)
            return httpx.Response(204)
        if r.url.path.endswith("/messages"):
            return httpx.Response(201, json={"id": "M1"})
        return httpx.Response(400, json={"error": {"code": "ErrorInvalidRequest"}})

    with pytest.raises(graph.GraphError):
        _g(h).criar_rascunho("j@x", _msg(("a.pdf", b"1")))
    assert deletes == ["/v1.0/users/j@x/messages/M1"]


def test_sem_permissao_levanta_em_vez_de_fingir_sucesso():
    g = _g(lambda r: httpx.Response(403, json={"error": {"code": "ErrorAccessDenied"}}))
    with pytest.raises(graph.GraphError, match="403"):
        g.criar_rascunho("j@x", _msg())


class _Clientes:
    def __init__(self, g):
        self.graph = g


def test_criar_usa_graph_por_padrao_e_devolve_id():
    chamadas = []

    class G:
        def criar_rascunho(self, caixa, msg):
            chamadas.append(caixa)
            return {"id": "M9"}

    cfg = SimpleNamespace(rascunho_via="graph", rascunho_caixa="juridico@x",
                          powerautomate_rascunho_url="https://nao-usar")
    assert rascunho.criar(cfg, _Clientes(G()), {}) == "M9"
    assert chamadas == ["juridico@x"]


def test_criar_graph_sem_cliente_levanta():
    cfg = SimpleNamespace(rascunho_via="graph", rascunho_caixa="j@x", powerautomate_rascunho_url="")
    with pytest.raises(RuntimeError, match="GRAPH"):
        rascunho.criar(cfg, None, {})


def test_criar_via_invalida_levanta():
    cfg = SimpleNamespace(rascunho_via="email", rascunho_caixa="", powerautomate_rascunho_url="")
    with pytest.raises(RuntimeError, match="RASCUNHO_VIA"):
        rascunho.criar(cfg, _Clientes(object()), {})
