"""H4-F29A - gate operacional de convenio SEFIN no servico."""

from types import SimpleNamespace

import pytest

from app.fiscal import nfse_service as service
from app.fiscal.providers.sefin_nacional_convenio import ResultadoConvenioMunicipal
from app.fiscal.providers.sefin_nacional_parametrizacao import ValidacaoConvenioSefinInvalida


def _documento(*, status="PENDENTE_ENVIO", provider="SEFIN_NACIONAL", ambiente="HOMOLOGACAO"):
    return SimpleNamespace(
        id=10,
        status=status,
        provider=provider,
        ambiente=ambiente,
    )


def _config(*, provider="SEFIN_NACIONAL", ambiente="HOMOLOGACAO"):
    return SimpleNamespace(
        id=1,
        provider=provider,
        ambiente=ambiente,
    )


def _ordem():
    return SimpleNamespace(id=20)


def test_h4f29_001_convenio_ativo_retorna_get_sem_post(monkeypatch):
    chamadas = []
    documento = _documento()

    monkeypatch.setattr(
        service,
        "reconstruir_payload_sefin_para_envio",
        lambda **kwargs: chamadas.append("reconstruir") or {
            "provider": "SEFIN_NACIONAL",
            "conteudo": b"<DPS>OK</DPS>",
        },
    )

    monkeypatch.setattr(
        service,
        "carregar_certificado_a1_do_ambiente",
        lambda: SimpleNamespace(),
    )

    monkeypatch.setattr(
        service,
        "obter_configuracao_sefin",
        lambda ambiente: {"codigo_municipio": "3554508"},
    )

    monkeypatch.setattr(
        service,
        "executar_consulta_convenio_http",
        lambda **kwargs: chamadas.append("get_convenio") or ResultadoConvenioMunicipal(
            ambiente="HOMOLOGACAO",
            codigo_municipio="3554508",
            status_code=200,
            ativo=True,
            mensagem="Parametros do convenio recuperados com sucesso.",
            bloqueio_ambiental=False,
        ),
    )

    resultado = service.verificar_convenio_sefin_operacional(
        documento=documento,
        ordem_servico=_ordem(),
        configuracao=_config(),
    )

    assert resultado["ok"] is True
    assert resultado["provider"] == "SEFIN_NACIONAL"
    assert resultado["ambiente"] == "HOMOLOGACAO"
    assert resultado["codigo_municipio"] == "3554508"
    assert resultado["convenio_ativo"] is True
    assert resultado["metodo"] == "GET"
    assert resultado["post_executado"] is False
    assert resultado["transmissao_executada"] is False
    assert chamadas == ["reconstruir", "get_convenio"]
    assert documento.status == "PENDENTE_ENVIO"


def test_h4f29_002_convenio_inativo_bloqueia(monkeypatch):
    documento = _documento()

    monkeypatch.setattr(
        service,
        "reconstruir_payload_sefin_para_envio",
        lambda **kwargs: {
            "provider": "SEFIN_NACIONAL",
            "conteudo": b"<DPS>OK</DPS>",
        },
    )

    monkeypatch.setattr(
        service,
        "carregar_certificado_a1_do_ambiente",
        lambda: SimpleNamespace(),
    )

    monkeypatch.setattr(
        service,
        "obter_configuracao_sefin",
        lambda ambiente: {"codigo_municipio": "3554508"},
    )

    resultado_convenio = ResultadoConvenioMunicipal(
        ambiente="HOMOLOGACAO",
        codigo_municipio="3554508",
        status_code=404,
        ativo=False,
        mensagem="O convenio do municipio ainda nao esta ativo no Sistema Nacional da NFS-e.",
        bloqueio_ambiental=True,
    )

    def consulta_fake(**kwargs):
        exc = ValidacaoConvenioSefinInvalida(
            "Municipio sem convenio ativo no ambiente HOMOLOGACAO."
        )
        exc.resultado_convenio = resultado_convenio
        raise exc

    monkeypatch.setattr(
        service,
        "executar_consulta_convenio_http",
        consulta_fake,
    )

    with pytest.raises(
        service.TransmissaoNfseInvalida,
        match="HOMOLOGACAO SEFIN BLOQUEADA",
    ):
        service.verificar_convenio_sefin_operacional(
            documento=documento,
            ordem_servico=_ordem(),
            configuracao=_config(),
        )

    assert documento.status == "PENDENTE_ENVIO"


def test_h4f29_003_producao_bloqueada_antes_da_consulta(monkeypatch):
    consultas = []

    monkeypatch.setattr(
        service,
        "executar_consulta_convenio_http",
        lambda **kwargs: consultas.append(True),
    )

    with pytest.raises(
        service.TransmissaoNfseInvalida,
        match="somente em HOMOLOGACAO",
    ):
        service.verificar_convenio_sefin_operacional(
            documento=_documento(ambiente="PRODUCAO"),
            ordem_servico=_ordem(),
            configuracao=_config(ambiente="PRODUCAO"),
        )

    assert consultas == []


def test_h4f29_004_geisweb_nao_entra_no_gate_sefin(monkeypatch):
    consultas = []

    monkeypatch.setattr(
        service,
        "executar_consulta_convenio_http",
        lambda **kwargs: consultas.append(True),
    )

    with pytest.raises(
        service.TransmissaoNfseInvalida,
        match="somente para SEFIN_NACIONAL",
    ):
        service.verificar_convenio_sefin_operacional(
            documento=_documento(provider="GEISWEB"),
            ordem_servico=_ordem(),
            configuracao=_config(provider="GEISWEB"),
        )

    assert consultas == []


def test_h4f29_005_status_invalido_bloqueia_antes_de_rede(monkeypatch):
    chamadas = []

    monkeypatch.setattr(
        service,
        "reconstruir_payload_sefin_para_envio",
        lambda **kwargs: chamadas.append("reconstruir"),
    )

    monkeypatch.setattr(
        service,
        "carregar_certificado_a1_do_ambiente",
        lambda: chamadas.append("certificado"),
    )

    monkeypatch.setattr(
        service,
        "executar_consulta_convenio_http",
        lambda **kwargs: chamadas.append("get_convenio"),
    )

    with pytest.raises(
        service.TransicaoStatusNfseInvalida,
        match="PENDENTE_ENVIO",
    ):
        service.verificar_convenio_sefin_operacional(
            documento=_documento(status="PREPARADA"),
            ordem_servico=_ordem(),
            configuracao=_config(),
        )

    assert chamadas == []


def test_h4f29_006_rota_usa_gate_sefin_sem_transmissao():
    from pathlib import Path

    fonte = Path(
        "app/ordem_servico/ordem_servico_routes.py"
    ).read_text(
        encoding="utf-8-sig"
    )

    bloco = fonte[
        fonte.index(
            "def verificar_convenio_sefin_parcela"
        ):
        fonte.index(
            "def transmitir_nfse_parcela_homologacao"
        )
    ]

    assert "verificar_convenio_sefin_operacional" in bloco
    assert "CONVENIO SEFIN OK EM HOMOLOGACAO" in bloco
    assert "Nenhuma NFS-e foi transmitida" in bloco
    assert "transmitir_nfse_geisweb_homologacao_one_shot" not in bloco
    assert "executar_emissao_nfse_http" not in bloco
    assert "POST /nfse" not in bloco


def test_h4f29_007_ui_oferece_verificacao_sem_transmissao_sefin():
    from pathlib import Path

    fonte = Path(
        "app/ordem_servico/templates/os/_painel_fiscal_parcelas.html"
    ).read_text(
        encoding="utf-8"
    )

    assert "documento.provider == 'SEFIN_NACIONAL'" in fonte
    assert "documento.ambiente == 'HOMOLOGACAO'" in fonte
    assert "ordem_servico.verificar_convenio_sefin_parcela" in fonte
    assert "Verificar conv&ecirc;nio SEFIN" in fonte
    assert "Transmiss&atilde;o SEFIN Nacional ainda" in fonte
    assert "nenhum POST ser&aacute; executado" in fonte

    bloco_sefin = fonte[
        fonte.index(
            "{% elif documento.provider == 'SEFIN_NACIONAL' %}"
        ):
        fonte.index(
            "{% endif %}",
            fonte.index(
                "Transmiss&atilde;o SEFIN Nacional ainda"
            )
        )
    ]

    assert "transmitir_nfse_parcela_homologacao" not in bloco_sefin
    assert "TRANSMITIR" not in bloco_sefin
    assert "current_user.tipo_usuario == 'admin'" in bloco_sefin
    assert 'name="csrf_token_convenio_sefin"' in bloco_sefin
    assert 'value="{{ csrf_convenio_sefin() }}"' in bloco_sefin


@pytest.mark.parametrize(
    ("token_enviado", "status_esperado"),
    [(None, 400), ("invalido", 400), ("inválido", 400), ("valido", 302)],
    ids=["ausente", "invalido", "nao-ascii", "valido"],
)
def test_h4f29_008_rota_exige_csrf_antes_da_consulta(monkeypatch, token_enviado, status_esperado):
    from flask import Flask
    from flask_login import LoginManager, UserMixin

    from app.fiscal.configuracao_fiscal_model import ConfiguracaoFiscal
    from app.fiscal.nfse_documento_model import NfseDocumento
    from app.ordem_servico import ordem_servico_routes as rotas

    class Admin(UserMixin):
        id = "admin-h4f29"
        tipo_usuario = "admin"

    app = Flask(__name__)
    app.config.update(SECRET_KEY="chave-apenas-para-teste-h4f29", TESTING=True)
    login = LoginManager(app)
    login.user_loader(lambda _: Admin())
    app.register_blueprint(rotas.ordem_servico_bp)
    monkeypatch.setattr(rotas, "usuario_eh_colaborador", lambda: False)

    ordem = _ordem()
    documento = _documento()
    documento.configuracao_fiscal_id = 1
    config = _config()
    chamadas = []

    class ConsultaFake:
        def __init__(self, nome, objeto):
            self.nome = nome
            self.objeto = objeto

        def filter_by(self, **kwargs):
            chamadas.append(self.nome)
            return self

        def first(self):
            return self.objeto

    def obter_configuracao(modelo, chave):
        chamadas.append("configuracao")
        assert modelo is ConfiguracaoFiscal
        assert chave == documento.configuracao_fiscal_id
        return config

    def verificar(**kwargs):
        chamadas.append("verificar")
        assert kwargs == dict(documento=documento, ordem_servico=ordem, configuracao=config)
        return {"codigo_municipio": "3554508"}

    class OrdemFake:
        query = ConsultaFake("ordem", ordem)

    class DocumentoFake:
        query = ConsultaFake("documento", documento)

    import sys

    monkeypatch.setattr(rotas, "OrdemServico", OrdemFake)
    monkeypatch.setattr(
        sys.modules[NfseDocumento.__module__], "NfseDocumento", DocumentoFake
    )
    monkeypatch.setattr(rotas, "db", SimpleNamespace(session=SimpleNamespace(get=obter_configuracao)))
    monkeypatch.setattr(service, "verificar_convenio_sefin_operacional", verificar)

    with app.test_request_context():
        token = rotas._contexto_csrf_convenio_sefin()["csrf_convenio_sefin"]()
        assert token
        assert rotas._gerar_csrf_convenio_sefin() == token

    client = app.test_client()
    with client.session_transaction() as sessao:
        sessao["_user_id"] = Admin.id
        sessao[rotas._CSRF_CONVENIO_SEFIN_SESSAO] = token

    data = {}
    if token_enviado is not None:
        data["csrf_token_convenio_sefin"] = token if token_enviado == "valido" else token_enviado

    resposta = client.post("/20/fiscal/parcela/10/verificar-convenio-sefin", data=data)

    assert resposta.status_code == status_esperado
    if status_esperado == 302:
        assert chamadas == ["ordem", "documento", "configuracao", "verificar"]
        with client.session_transaction() as sessao:
            assert any("Nenhuma NFS-e foi transmitida." in texto for _, texto in sessao["_flashes"])
    else:
        assert chamadas == []
        assert "Token CSRF inválido." in resposta.get_data(as_text=True)
