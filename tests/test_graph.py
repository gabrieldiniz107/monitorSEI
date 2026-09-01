"""Renovação do token app-only (incidente do Ofício 773, 01/09/2026).

Uma execução do coletivo pode passar da hora de vida do token (~1h); quando isso acontece
DEPOIS da ciência, o 401 vira `TratativaIncompleta` e alguém tem de publicar à mão.
"""
import time

import httpx
import pytest

from seibot import graph


def _cliente(handler, *, cred=("t", "c", "s"), expira_em=0.0):
    transporte = httpx.MockTransport(handler)
    return graph.GraphSharePoint(token="velho", site_id="site",
                                 _http=httpx.Client(transport=transporte),
                                 _cred=cred, _expira_em=expira_em)


def test_hdr_renova_token_perto_de_expirar(monkeypatch):
    chamadas = []
    monkeypatch.setattr(graph, "_obter_token_exp",
                        lambda *a: (chamadas.append(a) or ("novo", 3600)))
    g = _cliente(lambda r: httpx.Response(200, json={}), expira_em=time.time() + 60)
    assert g._hdr()["Authorization"] == "Bearer novo"
    assert len(chamadas) == 1
    # dentro da validade, não bate no endpoint de token de novo
    assert g._hdr()["Authorization"] == "Bearer novo"
    assert len(chamadas) == 1


def test_hdr_nao_renova_sem_credenciais():
    g = _cliente(lambda r: httpx.Response(200, json={}), cred=())
    assert g._hdr()["Authorization"] == "Bearer velho"


def test_401_no_meio_da_publicacao_renova_e_retenta(monkeypatch):
    monkeypatch.setattr(graph, "_obter_token_exp", lambda *a: ("novo", 3600))
    vistos = []

    def handler(request):
        vistos.append(request.headers["Authorization"])
        if len(vistos) == 1:
            return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
        return httpx.Response(200, json={"webUrl": "https://sp/pasta"})

    g = _cliente(handler, expira_em=time.time() + 3600)
    assert g.item_do_drive("drive", "Ofícios/Ofício 773") == {"webUrl": "https://sp/pasta"}
    assert vistos == ["Bearer velho", "Bearer novo"]


def test_401_sem_credenciais_continua_falhando():
    g = _cliente(lambda r: httpx.Response(401, json={}), cred=())
    with pytest.raises(graph.GraphError):
        g.item_do_drive("drive", "x")
