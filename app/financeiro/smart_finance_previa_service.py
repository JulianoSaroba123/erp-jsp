"""P1.03: prévia consultiva de extrato. Não importa, não concilia, não grava.

Reaproveita o parser e os fingerprints existentes. A prévia não é autorização
para importar: o futuro serviço de confirmação deve revalidar conta, arquivo,
chaves e concorrência e preservar o conteúdo original.
"""
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256

MAX_BYTES = 5 * 1024 * 1024
MAX_MOVIMENTOS = 5000
CENTAVO = Decimal('0.01')
MAX_VALOR = Decimal('9999999999.99')


def _fato(m):
    return m['data_movimento'], m['valor'], m['tipo_movimento']


def _classificar(movimentos, existentes):
    """Classificação conservadora. existentes são linhas persistidas da conta.

    Data/valor/tipo só indicam possível colisão, nunca provam duplicidade.
    Fingerprints sem FITID comum não resolvem ocorrências ambíguas em arquivos
    sobrepostos. Identidades contraditórias e inativos vão para revisão.
    """
    por_fp, por_fitid, por_fato = defaultdict(list), defaultdict(list), defaultdict(list)
    for e in existentes:
        if e.fingerprint_importacao:
            por_fp[e.fingerprint_importacao].append(e)
        if e.identificador_externo:
            por_fitid[e.identificador_externo].append(e)
        por_fato[(e.data_movimento, e.valor, e.tipo_movimento)].append(e)
    freq_fitid = Counter(m['identificador_externo'] for m in movimentos if m['identificador_externo'])
    freq_fato = Counter(_fato(m) for m in movimentos)
    saida = []
    for m in movimentos:
        fitid = m['identificador_externo']
        fp = por_fp.get(m['fingerprint'], [])
        fid = por_fitid.get(fitid, []) if fitid else []
        exatos = {e.id: e for e in [*fp, *fid]}
        semelhantes = por_fato.get(_fato(m), [])
        candidatos = sorted(set(exatos) | {e.id for e in semelhantes})
        status, motivo, extrato_id = 'revisao', '', None
        if fitid and freq_fitid[fitid] > 1:
            motivo = 'fitid_repetido_no_arquivo'
        elif len(exatos) > 1:
            motivo = 'chaves_em_conflito'
        elif exatos:
            e = next(iter(exatos.values()))
            fitid_comum = bool(fitid and fitid == e.identificador_externo)
            if not e.ativo:
                motivo = 'registro_inativo'
            elif (e.data_movimento, e.valor, e.tipo_movimento) != _fato(m):
                motivo = 'dados_financeiros_divergentes'
            elif fitid and e.identificador_externo and not fitid_comum:
                motivo = 'fingerprint_com_fitid_divergente'
            elif not fitid_comum and (freq_fato[_fato(m)] > 1 or len(semelhantes) > 1):
                motivo = 'ocorrencia_sem_identidade_inequivoca'
            else:
                status = 'ja_conciliado' if e.conciliado else 'ja_importado'
                motivo = 'fitid_correspondente' if fitid_comum else 'fingerprint_correspondente'
                extrato_id = e.id
        elif semelhantes:
            motivo = 'possivel_sobreposicao_sem_chave'
        else:
            status, motivo = 'novo_candidato', 'sem_correspondencia_encontrada'
        saida.append(dict(m, status_previa=status, motivo=motivo,
                          extrato_existente_id=extrato_id, candidatos_ids=candidatos))
    return saida


def _preparar(conteudo, nome_arquivo, conta_id):
    from app.financeiro.extrato_importacao_service import (
        ErroImportacaoExtrato, parse_arquivo, gerar_fingerprints,
    )
    if type(conta_id) is not int or conta_id <= 0:
        raise ErroImportacaoExtrato('Conta bancária inválida.')
    if not isinstance(conteudo, bytes) or not conteudo or len(conteudo) > MAX_BYTES:
        raise ErroImportacaoExtrato('Arquivo vazio, inválido ou maior que 5 MiB.')
    if not isinstance(nome_arquivo, str) or not nome_arquivo.strip():
        raise ErroImportacaoExtrato('Nome de arquivo inválido.')
    resultado = parse_arquivo(conteudo, nome_arquivo)
    if len(resultado.movimentos) + len(resultado.erros) > MAX_MOVIMENTOS:
        raise ErroImportacaoExtrato('Limite de 5000 movimentos/erros por prévia.')
    validos, erros = [], list(resultado.erros)
    for m in resultado.movimentos:
        v = m['valor']
        fitid = m['identificador_externo']
        if (not v.is_finite() or v <= 0 or v > MAX_VALOR or v != v.quantize(CENTAVO)):
            erros.append({'linha': m['linha_origem'], 'erro': 'Valor inválido: exige centavos exatos, positivo e dentro do limite.'})
            continue
        if fitid and len(fitid) > 255:
            erros.append({'linha': m['linha_origem'], 'erro': 'Identificador externo excede 255 caracteres.'})
            continue
        validos.append(dict(m))
    # Gerar chaves apenas para valores válidos, sem modificar o parser legado.
    gerar_fingerprints(validos, conta_chave=str(conta_id))
    return resultado.formato, validos, sorted(erros, key=lambda e: e['linha'])


def prever_importacao(conteudo, nome_arquivo, conta_id, *, session=None):
    """Somente SELECT, sem autoflush. Não confirma nem desfaz a sessão.

    O retorno preserva Decimal/date e inclui SHA-256 dos bytes recebidos.
    O arquivo original ainda NÃO é persistido nesta etapa.
    """
    from sqlalchemy import or_
    from app.extensoes import db
    from app.financeiro.financeiro_model import ContaBancaria, ExtratoBancario
    from app.financeiro.extrato_importacao_service import ErroImportacaoExtrato, resumir_movimentos
    formato, movimentos, erros = _preparar(conteudo, nome_arquivo, conta_id)
    if session is None:
        session = db.session
    E = ExtratoBancario
    existentes = {}
    with session.no_autoflush:
        conta = session.query(ContaBancaria.id).filter_by(id=conta_id, ativo=True, ativa=True).one_or_none()
        if conta is None:
            raise ErroImportacaoExtrato('Conta inexistente ou inativa.')
        # Consultar chaves exatas mesmo quando a data diverge, e candidatos
        # da mesma data mesmo quando não têm fingerprint/FITID (legado).
        for inicio in range(0, len(movimentos), 200):
            bloco = movimentos[inicio:inicio + 200]
            datas = {m['data_movimento'] for m in bloco}
            fps = {m['fingerprint'] for m in bloco}
            fitids = {m['identificador_externo'] for m in bloco if m['identificador_externo']}
            criterios = [E.data_movimento.in_(datas), E.fingerprint_importacao.in_(fps)]
            if fitids:
                criterios.append(E.identificador_externo.in_(fitids))
            linhas = session.query(E.id, E.data_movimento, E.valor, E.tipo_movimento,
                E.fingerprint_importacao, E.identificador_externo, E.ativo, E.conciliado
            ).filter(E.conta_bancaria_id == conta_id, or_(*criterios)).all()
            existentes.update({e.id: e for e in linhas})
    linhas = _classificar(movimentos, existentes.values())
    estados = ('novo_candidato', 'ja_importado', 'ja_conciliado', 'revisao')
    return {
        'conta_id': conta_id, 'formato': formato, 'arquivo_sha256': sha256(conteudo).hexdigest(),
        'tamanho_bytes': len(conteudo), 'movimentos': linhas, 'erros': erros,
        'resumo': resumir_movimentos(linhas),
        'resumo_por_status': {s: resumir_movimentos([m for m in linhas if m['status_previa'] == s]) for s in estados},
        'linhas_analisadas': len(linhas) + len(erros),
        'somente_previa': True,
    }
