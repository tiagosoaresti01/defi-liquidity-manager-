"""
DeFi Liquidity Manager — painel de pools de liquidez (Streamlit).

Foco: acompanhar coleta de taxas rumo à escada de metas
(R$ 1 → 2 → 3 → 5 → 10/dia), posições CLMM/AMM, movimentações,
oportunidades em quatro camadas (Base/DefiLlama, Pares Correlacionados/
DefiLlama, Tokens de Ações/GeckoTerminal e Radar Degen/GeckoTerminal),
simulação de faixa, guia
de análise com checklist, pools favoritas e plataformas de apoio.

Segurança:
- Nenhuma seed phrase/chave privada de carteira é usada ou pedida.
- Endereços de carteira aqui são apenas públicos, para referência.
- Hospedagem (Streamlit Community Cloud + Supabase): se os secrets
  SUPABASE_URL e SUPABASE_KEY existirem (st.secrets ou variáveis de
  ambiente), o estado (positions/movements/settings) é lido/gravado
  na tabela portfolio_state do Supabase via REST, e a senha vem do
  secret DASHBOARD_PASSWORD. Sem esses secrets, usa o portfolio.json
  local (comportamento Colab/local original, seed e migração intactos).
- NENHUM segredo real fica neste código — só os NOMES dos secrets.
  A SUPABASE_KEY (service_role) vive apenas nos secrets do Streamlit,
  no servidor; nunca vai para o navegador nem para o GitHub.
"""

import csv
import html
import hashlib
import hmac
import io
import json
import math
import os
import re
import shutil
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    import streamlit as st
except ImportError:  # permite importar/testar as funções puras sem Streamlit
    st = None

try:
    import pandas as pd
except ImportError:
    pd = None

try:
    import altair as alt
except ImportError:  # gráficos caem para st.line_chart/bar_chart
    alt = None

try:
    import requests
except ImportError:  # fallback urllib na camada Supabase
    requests = None


# ----------------------------------------------------------------------
# Configuração e constantes
# ----------------------------------------------------------------------

def default_json_path():
    """Caminho do arquivo de dados (sobrescrevível por variável de ambiente)."""
    env = os.environ.get("PORTFOLIO_JSON_PATH")
    if env:
        return Path(env)
    if Path("/content").exists():  # Google Colab
        return Path("/content/DeFi_Liquidity_Manager/data/portfolio.json")
    return Path(__file__).resolve().parent / "data" / "portfolio.json"


JSON_PATH = default_json_path()

NETWORKS = ["Solana", "Polygon", "Base", "Arbitrum", "Robinhood Chain",
            "BNB Chain", "Avalanche", "Optimism", "Ethereum", "Outra"]
ACTIONS = ["abertura", "aumento", "coleta", "rebalanceamento",
           "retirada", "fechamento"]
DEFAULT_USD_BRL = 5.40  # apenas padrão editável na aba Meta & Coletas

# Projeção "Caminho para os R$ 100 mil" (comparativo de 2026-12-15:
# investimento tradicional vs pools, R$ 1.000 + R$ 300/mês). Valores
# editáveis na aba Meta & Coletas e persistidos em settings; as taxas
# das pools são líquidas estimadas (já descontando perdas, tempo fora
# da faixa, gas e swaps), nunca promessa de rendimento.
PROJECTION_DEFAULTS = {
    "projection_initial_brl": 1000.0,
    "projection_monthly_brl": 300.0,
    "projection_goal_brl": 100000.0,
    "projection_rate_traditional_pct": 14.0,
    "projection_rate_pools_pct": 30.0,
    "projection_rate_pools_good_pct": 50.0,
}
# Marcas intermediárias do card fixo no topo (a meta editável entra
# sempre como última marca, mesmo se for alterada na projeção).
GOAL_MILESTONES_BRL = [1000.0, 2500.0, 5000.0, 10000.0, 25000.0,
                       50000.0, 75000.0, 100000.0]

# Estratégia 4+1 aprovada em 2026-12-27: quatro pools principais
# geram taxas para criar/alimentar uma quinta de maior risco. Ao
# atingir a meta, a quinta fecha por inteiro, reforça/cria uma
# principal e volta a zero; a nova quinta nasce da semente formada
# só com rendimentos das principais. Valores editáveis na aba
# Meta & Coletas e persistidos em settings.
STRATEGY_DEFAULTS = {
    "strategy_main_target_count": 4.0,
    "strategy_fifth_target_usd": 50.0,
    "strategy_seed_target_usd": 10.0,
    "strategy_seed_accumulated_usd": 0.0,
    "strategy_accumulated_new_brl": 46.0,
}
STRATEGY_FIFTH_MATCH_DEFAULT = "CASHCAT"


# ----------------------------------------------------------------------
# Guia de Análise, Favoritas e Plataformas (2026-12-15)
# ----------------------------------------------------------------------
# Tiago pediu o processo de avaliação (o mesmo usado na CHUMP) dentro
# do painel, para não precisar caçar no histórico da conversa. As
# etapas abaixo são a sequência completa, em linguagem simples; o
# checklist da aba Guia usa os mesmos ids e pode ser salvo numa pool
# favorita para retomar o estudo depois.

FAVORITE_STATUSES = ["estudando", "aprovada p/ teste", "observando",
                     "descartada"]
FAVORITE_SOURCES = {
    "manual": "cadastro manual",
    "base": "Oportunidades · Base (DefiLlama)",
    "correlacionadas": "Oportunidades · Pares Correlacionados (DefiLlama)",
    "degen": "Oportunidades · Radar Degen (GeckoTerminal)",
    "acoes": "Oportunidades · Tokens de Ações (GeckoTerminal)",
}

GUIDE_STEPS = [
    {
        "id": "identificar", "icon": "🔎", "short": "Pool exata",
        "title": "Identificar a pool exata",
        "where": "Link da pool na DEX + fonte (DefiLlama/GeckoTerminal/"
                 "DexScreener) + explorador da rede",
        "do": "Anote rede, DEX, par, fee tier, endereço da pool e "
              "contrato do token. Confira os primeiros e últimos "
              "caracteres do contrato na tela da DEX.",
        "ok": "Todos os identificadores batem entre a fonte, a DEX e "
              "o explorador; é a pool com liquidez/volume de verdade "
              "(a principal do token).",
        "alert": "Só o nome/ticker bate. Token cópia tem o mesmo nome "
                 "e pool vazia — nome igual não prova nada.",
    },
    {
        "id": "grafico", "icon": "📈", "short": "Gráfico/momento",
        "title": "Gráfico e momento de entrada",
        "where": "DexScreener ou GeckoTerminal (gráfico da pool)",
        "do": "Olhe a idade da pool, o caminho do preço (base, subida, "
              "queda) e onde o preço está em relação aos topos e "
              "fundos recentes.",
        "ok": "Preço formando base ou recuado de um topo, com "
              "negociação contínua — não é o primeiro candle de uma "
              "pool recém-criada.",
        "alert": "Preço esticado no topo após multiplicar em horas, "
                 "ou queda livre sem sinal de fundo. Entrar aí é "
                 "comprar o token no ponto mais caro.",
    },
    {
        "id": "atividade", "icon": "🌊", "short": "Volume/liquidez",
        "title": "Volume, liquidez e quem está negociando",
        "where": "DexScreener/GeckoTerminal (liquidez, volume, "
                 "transações, makers/traders únicos) e aba "
                 "Oportunidades do painel",
        "do": "Compare volume 24h com a liquidez (TVL): fee boa vem "
              "de volume alto em relação ao tamanho da pool. Veja "
              "transações E traders únicos, não só um dos dois.",
        "ok": "Volume consistente em relação ao TVL, liquidez de "
              "saída suficiente para o seu tamanho e muitos traders "
              "diferentes negociando.",
        "alert": "Muitas transações com poucos traders únicos (pode "
                 "ser bot/wash trading inflando o volume), liquidez "
                 "minúscula ou volume que apareceu do nada. Foi o "
                 "ponto de atenção da CHUMP: 996 transações, só 142 "
                 "traders únicos.",
    },
    {
        "id": "contrato", "icon": "🛡️", "short": "Risco do contrato",
        "title": "Risco do contrato (pode travar o token?)",
        "where": "Scanner de contrato (Coinvote, dados GoPlus) + "
                 "explorador da rede (contrato e holders); na "
                 "dúvida, conferir com o Muse antes",
        "do": "Cole o endereço do contrato no scanner e leia as "
              "linhas: honeypot (compra, mas não vende), mint "
              "function, blacklist function, transfers can be "
              "paused (pausar transferências), ownership (dono "
              "ainda manda?) e top 10 holders (concentração). "
              "Confira o mesmo contrato no explorador.",
        "ok": "Sem poderes de travar o token, sem mint livre e "
              "holders razoavelmente distribuídos.",
        "alert": "Qualquer poder de pausar/bloquear/mintar ou uma "
                 "carteira com fatia enorme. Foi o que reprovou a "
                 "BONER: APR altíssimo não compensa o risco de o "
                 "token ficar preso.",
    },
    {
        "id": "fees_reais", "icon": "🧮", "short": "Fees p/ seu aporte",
        "title": "Traduzir o APR de vitrine para o seu aporte",
        "where": "Aba Oportunidades do painel (fees/dia p/ seu "
                 "aporte) + Poolfish/Metrix para conferir",
        "do": "Converta o APR em fees/dia estimadas para o valor que "
              "você realmente vai colocar, já contando que seu "
              "dinheiro dilui a pool (sua fatia = aporte ÷ "
              "(TVL + aporte)). Desconte mentalmente: tempo fora da "
              "faixa sem coletar, impermanent loss/queda do token e "
              "custos de montar, coletar e desmontar. Em DEX de fee "
              "dinâmica (Ramses, Aero Slipstream), o APR/fees do "
              "painel é só TETO teórico (marcado com ≤): a fee real "
              "oscila abaixo da tier, pode haver split das fees com "
              "o protocolo e recompensas separadas — confira o "
              "número real na tela da DEX antes de entrar.",
        "ok": "As fees/dia estimadas pagam os custos de entrada e "
              "saída em poucos dias e fazem sentido para a sua "
              "escada de metas (R$ 1 → 2 → 3 → 5 → 10/dia).",
        "alert": "APR de milhares de % que vira centavos para o seu "
                 "aporte, ou que só existe anualizando um único dia "
                 "anormal de volume. Em fee dinâmica, tratar o APR "
                 "de vitrine como estimativa em vez de teto: ele "
                 "supõe a fee máxima e 100% das fees para o LP.",
    },
    {
        "id": "faixa", "icon": "🎯", "short": "Faixa e fee tier",
        "title": "Faixa de preço e fee tier",
        "where": "Simulador de Faixa do painel + tela da DEX",
        "do": "Escolha o fee tier da pool existente (não crie uma "
              "pool nova sem querer) e a largura da faixa: estreita "
              "coleta mais por dia, mas sai do range rápido; larga "
              "coleta menos e aguenta mais movimento. Pense no que "
              "acontece fora da faixa dos dois lados: acima, você "
              "fica 100% no ativo estável; abaixo, 100% no token "
              "que caiu.",
        "ok": "Faixa compatível com a volatilidade do par e com o "
              "tempo que você consegue acompanhar (ex.: na degen, "
              "faixa ampla tipo -50%/+100%).",
        "alert": "Faixa estreita em token que anda 30% num dia, ou "
                 "clicar num atalho de estratégia da DEX que "
                 "sobrescreve a faixa combinada sem você perceber.",
    },
    {
        "id": "rota", "icon": "🛣️", "short": "Rota e custos",
        "title": "Rota do dinheiro e custos totais",
        "where": "Onde o dinheiro está hoje (corretora/carteira) + "
                 "DEX da rede destino",
        "do": "Desenhe o caminho: onde o dinheiro está, se precisa "
              "de bridge, qual token paga o gas na rede destino e "
              "quanto custam swap + bridge + gas de montar e, "
              "depois, de desmontar. Mesmo endereço em redes "
              "diferentes são saldos separados.",
        "ok": "Rota simples, gas reservado na rede destino e custo "
              "total pequeno em relação ao aporte e às fees "
              "esperadas.",
        "alert": "Bridge/swap comendo uma fatia grande do teste, ou "
                 "chegar na rede sem o token do gas para sair.",
    },
    {
        "id": "tamanho", "icon": "⚖️", "short": "Tamanho do teste",
        "title": "Tamanho do teste e capital por faixa de risco",
        "where": "Sua escada de metas e o capital separado de cada "
                 "camada (base, correlacionada, degen)",
        "do": "Defina o valor antes de abrir: pool estabelecida pode "
              "receber o aporte planejado; pool extrema/degen só "
              "com o menor valor possível, do capital separado que "
              "você aceita perder inteiro.",
        "ok": "Valor definido, dentro da camada certa e sem "
              "comprometer o dinheiro das outras posições.",
        "alert": "Aumentar o valor no impulso porque o APR da tela é "
                 "bonito, ou usar dinheiro da base numa pool degen.",
    },
    {
        "id": "gatilhos", "icon": "🚦", "short": "Gatilhos de saída",
        "title": "Gatilhos definidos antes de entrar",
        "where": "Anote nas notas da favorita, antes de assinar",
        "do": "Combine consigo mesmo: coletar fees com frequência "
              "(fee não coletada continua exposta à queda do "
              "token), o que faz você fechar (volume desabou, saiu "
              "da faixa e não volta, liquidez sumindo) e a zona de "
              "reentrada se fechar no topo.",
        "ok": "Coleta, saída e reentrada têm critério escrito antes "
              "da emoção do preço mexendo.",
        "alert": "Sair da faixa por cima e reabrir comprando o token "
                 "no topo por medo de ficar de fora — foi o que "
                 "você evitou na CHUMP ao encerrar e deixar no radar.",
    },
    {
        "id": "registrar", "icon": "📒", "short": "Registrar/monitorar",
        "title": "Registrar no painel e monitorar",
        "where": "Abas Posições e Movimentações deste painel",
        "do": "Ao abrir, registre rede, DEX, par, fee tier, faixa, "
              "capital, valores e o número público da posição "
              "(NFT), que serve para monitoramento somente leitura "
              "e não dá acesso à carteira. Coletas e fechamento "
              "entram nas Movimentações.",
        "ok": "Posição registrada com custo base certo e conferência "
              "de manhã e à noite de olho na faixa.",
        "alert": "Posição aberta sem registro: sem custo base, o "
                 "lucro real vira chute e a declaração futura "
                 "também.",
    },
]
GUIDE_STEP_IDS = [step["id"] for step in GUIDE_STEPS]

# Sinais que, sozinhos, reprovam a entrada no checklist do Guia.
GUIDE_CRITICAL_ALERTS = [
    ("contrato_trava",
     "Contrato pode pausar/bloquear transferência, mintar, ter "
     "blacklist ou honeypot"),
    ("nao_confirmei",
     "Não confirmei a pool exata (rede, contrato e fee tier) — só "
     "o nome bate"),
    ("liquidez_saida",
     "Liquidez de saída minúscula ou sumindo (posso ficar preso)"),
    ("volume_concentrado",
     "Volume concentrado: muitas transações e poucos traders "
     "únicos (suspeita de bot/wash)"),
    ("topo_esticado",
     "Preço esticado no topo, sem base — eu entraria comprando no "
     "ponto mais caro"),
    ("custos_comem",
     "Custos de rota/montar/desmontar comem as fees esperadas"),
    ("capital_errado",
     "Valor maior do que aceito perder ou fora do capital separado "
     "da camada de risco"),
]
GUIDE_ALERT_IDS = [alert_id for alert_id, _ in GUIDE_CRITICAL_ALERTS]

# Plataformas de apoio, agrupadas pela função no fluxo de análise.
# Links conferidos em 2026-12-15. Análise é só leitura: conectar
# carteira, só na DEX oficial conferida, na hora de executar.
PLATFORMS = [
    ("1 · Descobrir e filtrar pools", [
        {
            "name": "DefiLlama Yields",
            "url": "https://defillama.com/yields",
            "step": "Etapas 3 e 5 do Guia",
            "serve": "Histórico de APY das pools grandes e filtro de "
                     "pares correlacionados (sem IL, sem "
                     "stablecoin). É a fonte das seções Base e "
                     "Pares Correlacionados do painel (a "
                     "BaniPool saiu por instabilidade).",
            "look": "APY base (fees) separado do APY reward "
                    "(incentivo temporário), APY de 7/30 dias para "
                    "não julgar por um dia só, TVL e volume.",
            "care": "Não traz o endereço da pool, só os tokens — por "
                    "isso o link de adicionar liquidez nem sempre é "
                    "direto. APY alto puxado por reward some quando "
                    "o incentivo acaba.",
        },
        {
            "name": "GeckoTerminal",
            "url": "https://www.geckoterminal.com/",
            "step": "Etapas 1, 2, 3 e 5 do Guia",
            "serve": "Pools pequenas e novas de muitas redes, com "
                     "gráfico, transações e idade da pool. É a "
                     "fonte do Radar Degen e da seção Tokens de "
                     "Ações do painel (busca por ticker: SPY na "
                     "Robinhood Chain, SPYx na Solana).",
            "look": "Liquidez, volume 24h, transações, variação de "
                    "preço, idade da pool e o endereço exato para "
                    "abrir na DEX.",
            "care": "Pool pequena mostra APR gigante por aritmética "
                    "(TVL minúsculo), não por qualidade. Fee "
                    "dinâmica/hook pode nem aparecer no nome. Na "
                    "busca por ticker de ação, cópia com o mesmo "
                    "nome aparece junto — confira o contrato/"
                    "emissor e a liquidez antes de confiar.",
        },
    ]),
    ("2 · Gráfico e atividade do token", [
        {
            "name": "DexScreener", "url": "https://dexscreener.com/",
            "step": "Etapas 1, 2 e 3 do Guia",
            "serve": "Gráfico ao vivo do par, preço, liquidez, "
                     "volume, transações e makers (traders únicos). "
                     "É a sua tela de leitura do momento do token.",
            "look": "Formato do gráfico (base ou topo esticado), "
                    "liquidez, volume, transações vs makers, idade "
                    "do par, FDV/market cap e se aquela é a pool "
                    "principal do token.",
            "care": "Foco em trading, não em LP: não mostra fee tier "
                    "nem sua faixa, e destaque/trending pode ser "
                    "pago pelo projeto. Gráfico bonito não prova "
                    "contrato seguro.",
        },
    ]),
    ("3 · Simular faixa e projetar fees", [
        {
            "name": "Poolfish (antes Uniswap.fish)",
            "url": "https://www.uniswap.fish/",
            "step": "Etapas 5 e 6 do Guia",
            "serve": "Estimativa rápida de fees/APR e impermanent "
                     "loss para uma faixa Uniswap V3, além da lista "
                     "de pools. Foi incorporada à Metrix Finance "
                     "em agosto de 2026: as tabelas seguem no "
                     "uniswap.fish com dados da Metrix e as "
                     "calculadoras abrem na Metrix.",
            "look": "Fees estimadas para o seu depósito e a sua "
                    "faixa, e quanto do pool seria seu.",
            "care": "Estimativa a partir do volume recente: se o "
                    "volume cair ou o preço sair da faixa, o número "
                    "não se realiza. Não precisa assinar nada para "
                    "o nosso fluxo.",
        },
        {
            "name": "Metrix Finance", "url": "https://metrix.finance/",
            "step": "Etapas 5 e 6 do Guia",
            "serve": "Backtest da faixa no histórico real da pool: "
                     "você escolhe faixa e período e vê o que ela "
                     "teria rendido, com impermanent loss incluído. "
                     "Cobre Uniswap V3/V4 e várias DEX/redes e "
                     "acompanha posições.",
            "look": "Se a faixa teria ficado dentro do preço, fees "
                    "no período, IL e comparação com simplesmente "
                    "segurar os tokens.",
            "care": "Passado não garante futuro, e parte das "
                    "funções é paga (pode pedir conta gratuita). "
                    "Você não precisa assinar nada para o nosso "
                    "fluxo — o painel já traduz o APR para o seu "
                    "aporte.",
        },
    ]),
    ("4 · Confirmar e executar na DEX", [
        {
            "name": "Uniswap", "url": "https://app.uniswap.org/",
            "step": "Etapas 1, 6, 7 e 9 do Guia",
            "serve": "Onde suas posições de Polygon e Robinhood "
                     "Chain vivem: confirmar fee tier, faixa, "
                     "valores dos dois lados, coletar e fechar.",
            "look": "Rede certa no topo, contrato do token "
                    "(começo/fim), fee tier da pool existente, "
                    "faixa digitada e valores pedidos de cada lado "
                    "antes de assinar.",
            "care": "Só conecte a carteira no endereço oficial "
                    "conferido. Atalhos de estratégia de preço "
                    "sobrescrevem a faixa digitada; o padrão V4 pode "
                    "criar pool nova e vazia em vez de usar a V3 "
                    "existente.",
        },
        {
            "name": "Raydium",
            "url": "https://raydium.io/liquidity-pools/",
            "step": "Etapas 1, 6, 7 e 9 do Guia",
            "serve": "Onde sua posição SOL/USDC da Solana vive "
                     "(CLMM): conferir faixa, pending yield, "
                     "coletar (Harvest) e fechar.",
            "look": "Pool CLMM certa e fee tier, preço dentro da "
                    "faixa, pending yield acumulado e saldo fora da "
                    "pool para gas.",
            "care": "Só conecte a carteira no endereço oficial "
                    "conferido. Valor exibido em portfólio pode "
                    "usar preço defasado — o que vale é a cotação "
                    "da pool na hora de trocar.",
        },
        {
            "name": "Aero (antiga Aerodrome)",
            "url": "https://app.aero.xyz/",
            "step": "Etapas 1, 6, 7 e 9 do Guia",
            "serve": "Aerodrome e Velodrome fundiram e viraram "
                     "Aero (app.aero.xyz), inclusive na Robinhood "
                     "Chain. O site antigo aerodrome.finance é "
                     "legado: buscar pelo nome lá acha pool "
                     "homônima vazia de outra rede.",
            "look": "Selo da rede (Robinhood), par e fee tier da "
                    "pool aberta pelo link do painel, que já leva "
                    "ao endereço exato da pool.",
            "care": "Fee dinâmica (Slipstream): o APR/fees do "
                    "painel é TETO teórico (≤), pois usa a tier "
                    "estática e supõe 100% das fees para o LP; a "
                    "fee real oscila, pode haver split com o "
                    "protocolo/gauge e recompensas separadas. "
                    "Confira o número real na tela da Aero antes "
                    "de entrar. Nunca entre por busca de "
                    "nome/símbolo; confira rede, par e endereço "
                    "antes de conectar a carteira ou assinar.",
        },
        {
            "name": "Ramses",
            "url": "https://www.ramses.xyz/",
            "step": "Etapas 1, 6, 7 e 9 do Guia",
            "serve": "DEX com pools concentradas também na "
                     "Robinhood Chain (ex.: PONS/WETH). O link do "
                     "painel já abre a pool exata com a rede certa.",
            "look": "Rede Robinhood no topo, par, TVL/volume "
                    "batendo com o GeckoTerminal, fee dinâmica "
                    "atual, split das fees, recompensas de época "
                    "e APR exibido pela própria Ramses antes de "
                    "depositar.",
            "care": "Fee dinâmica: o APR/fees do painel é TETO "
                    "teórico (≤), pois usa a tier estática do "
                    "GeckoTerminal e supõe 100% das fees para o "
                    "LP. Exemplo verificado em 19/12/2026 na "
                    "PONS/WETH: tier de 1% no GeckoTerminal, fee "
                    "de 0,18% na tela, fees reais de 24h de "
                    "US$ 7,10 mil contra teto de US$ 35,7 mil, "
                    "split 75% LP / 25% buybacks e recompensas "
                    "separadas. O split varia por pool — confira "
                    "na tela da DEX. A identidade da pool é "
                    "endereço + rede.",
        },
    ]),
    ("5 · Contrato, holders e transações (scanner + exploradores)", [
        {
            "name": "Coinvote Token Scanner (dados GoPlus)",
            "url": "https://coinvote.cc/token-scanner/robinhood",
            "step": "Etapa 4 do Guia",
            "serve": "Scanner gratuito de contrato: cole o endereço do "
                     "token, escolha a rede (cobre Robinhood Chain, "
                     "Polygon, Base, Arbitrum, Solana e outras) e ele "
                     "mostra, com dados da GoPlus, se o contrato pode "
                     "travar o token. Não pede conta nem conexão de "
                     "carteira.",
            "look": "As linhas honeypot (não), mint function (não), "
                    "blacklist function (não), transfers can be paused "
                    "(não), ownership (dono renunciou ou ainda manda), "
                    "taxa de compra/venda e top 10 holders "
                    "(concentração nas maiores carteiras). Qualquer "
                    "'sim' nos poderes de travar = sinal vermelho da "
                    "etapa 4.",
            "care": "É checagem automática, não auditoria: dado pode "
                    "faltar, atrasar ou mudar se o dono tiver poderes "
                    "no contrato. Scanner limpo não prova token "
                    "seguro — cruze com o explorador e com o gráfico "
                    "antes de decidir.",
        },
        {
            "name": "PolygonScan", "url": "https://polygonscan.com/",
            "step": "Etapas 1 e 4 do Guia",
            "serve": "Explorador da Polygon: contrato do token, "
                     "holders, transações e o NFT da sua posição.",
            "look": "Contrato verificado, distribuição de holders, "
                    "funções de pausa/mint/blacklist no código e "
                    "histórico de transferências.",
            "care": "Contrato verificado só significa que o código "
                    "publicado bate com o implantado — não é "
                    "auditoria nem selo de segurança.",
        },
        {
            "name": "Solscan + Solana Explorer",
            "url": "https://solscan.io/",
            "step": "Etapas 1 e 4 do Guia",
            "serve": "Exploradores da Solana (Solscan e o oficial "
                     "explorer.solana.com): token, holders, "
                     "transações e autoridades do mint/freeze.",
            "look": "Quem pode criar tokens (mint authority) ou "
                    "congelar contas (freeze authority), holders "
                    "concentrados e idade do token.",
            "care": "Na Solana o risco mora nas autoridades do "
                    "token: mint/freeze ativos nas mãos de uma "
                    "carteira são sinal de alerta, mesmo com gráfico "
                    "bonito.",
        },
        {
            "name": "Robinhood Chain Explorer (Blockscout)",
            "url": "https://robinhoodchain.blockscout.com/",
            "step": "Etapas 1 e 4 do Guia",
            "serve": "Explorador oficial da Robinhood Chain "
                     "(chain ID 4663): contrato do token, holders, "
                     "transações e o NFT da posição degen.",
            "look": "Contrato conferido pelo endereço exato, "
                    "holders, funções de pausa/bloqueio/mint e se o "
                    "dono renunciou ao contrato.",
            "care": "Rede nova atrai site cópia: use só este "
                    "endereço oficial. Explorador pedindo para "
                    "assinar transação não é explorador — feche a "
                    "página.",
        },
    ]),
]


# GeckoTerminal: API pública, sem chave. Slugs verificados ao vivo em
# 2026-12-13 (Polygon é "polygon_pos", não "polygon").
GECKO_API_BASE = "https://api.geckoterminal.com/api/v2"
GECKO_NETWORKS = {
    "Robinhood Chain": "robinhood",
    "Polygon": "polygon_pos",
    "Base": "base",
    "Solana": "solana",
    "Arbitrum": "arbitrum",
}
GECKO_SOURCES = {
    "Em alta (trending)": "trending_pools",
    "Maior volume": "pools",
    "Novas pools": "new_pools",
}

# Tokens de ações/ETFs tokenizados (2026-12-16, pedido do Tiago p/
# diversificar): lista branca de tickers conhecidos — busca por nome
# traz cópia/golpe com o mesmo ticker, então só entra pool em que um
# lado é exatamente o ticker da lista, o outro lado é cripto/stable
# conhecida e o contrato do token de ação é o de maior liquidez
# somada entre os resultados (cópia costuma ter pool vazia). Mesmo
# assim, conferir emissor/contrato antes de qualquer entrada: nome
# igual não garante ser o token oficial. Robinhood Chain usa o
# ticker puro (Stock Tokens da Robinhood, pares com USDG/WETH);
# Solana usa o sufixo "x" (xStocks da Backed, pares com USDC/SOL).
# Selo = faixa de risco do ativo por trás, não da pool: ETF amplo/
# ouro diversifica de verdade; MSTR é alavancada em BTC na prática
# e NÃO é camada defensiva; SPY/QQQ são a camada defensiva.
STOCK_TOKENS = {
    "SPY": ("S&P 500 (ETF)", "🟢 ETF amplo"),
    "QQQ": ("Nasdaq-100 (ETF)", "🟢 ETF amplo"),
    "GLD": ("Ouro (ETF)", "🟢 ETF amplo"),
    "AAPL": ("Apple", "🟡 Blue chip"),
    "MSFT": ("Microsoft", "🟡 Blue chip"),
    "NVDA": ("NVIDIA", "🟡 Blue chip"),
    "GOOGL": ("Alphabet/Google", "🟡 Blue chip"),
    "AMZN": ("Amazon", "🟡 Blue chip"),
    "META": ("Meta", "🟡 Blue chip"),
    "TSLA": ("Tesla", "🟠 Volátil"),
    "COIN": ("Coinbase", "🟠 Volátil"),
    "CRCL": ("Circle", "🟠 Volátil"),
    "MSTR": ("MicroStrategy/Strategy", "🟠 Volátil"),
}
STOCK_NETWORKS = {"Robinhood Chain": "robinhood", "Solana": "solana"}
STOCK_DEFAULT_TICKERS = ["SPY", "QQQ", "GLD", "NVDA", "AAPL",
                         "MSFT", "MSTR", "TSLA"]
# Outro lado do par: só cripto/stable conhecida (ação x ação fica
# fora — a ideia é diversificar contra cripto/stable).
STOCK_QUOTE_SYMBOLS = {"USDG", "USDC", "USDT", "WETH", "ETH", "SOL",
                       "cbBTC", "WBTC"}
GOAL_LADDER_BRL = [1.0, 2.0, 3.0, 5.0, 10.0]

# DefiLlama Yields: API pública, sem chave. Pares correlacionados são
# pools multi-token com ilRisk="no" e stablecoin=false (ex.: ETH/wstETH,
# WBTC/cbBTC): os dois lados representam quase o mesmo ativo, então a
# disparidade de preço entre eles é mínima — sem ser stablecoin.
DEFILLAMA_YIELDS_URL = "https://yields.llama.fi/pools"
CORRELATED_CHAINS = ["Solana", "Polygon", "Robinhood Chain", "Base",
                     "Arbitrum"]
# Vaults/automação e mercados de token único disfarçados de par: fora.
CORRELATED_EXCLUDE_PROJECTS = {"gmx-evm", "beefy", "stake-dao-yield",
                               "kamino-liquidity"}
# Camada Base (2026-12-16 à noite): mesma API da DefiLlama,
# recorte de pools grandes/estabelecidas. Redes baratas por
# padrão (gas baixo p/ montar/coletar/desmontar); Ethereum
# fica disponível só escolhendo à mão. Teto de APY base p/
# não trazer APR absurdo de pool minúscula p/ a camada base.
BASE_CHEAP_CHAINS = ["Solana", "Polygon", "Base", "Arbitrum",
                     "Robinhood Chain", "BSC", "Avalanche",
                     "Optimism"]
BASE_CHAIN_OPTIONS = ["todas (redes baratas)"] + BASE_CHEAP_CHAINS \
    + ["Ethereum"]
BASE_MAX_APY_BASE_PCT = 200.0
BASE_EXCLUDE_PROJECTS = set(CORRELATED_EXCLUDE_PROJECTS)

# Links de pool (verificados ao vivo em 2026-12-13). Regra de ouro:
# link direto só a partir de ENDEREÇO vindo da API, nunca só do nome
# do par (token cópia tem o mesmo nome). Sem endereço/mapeamento
# confiável, a célula fica vazia ou abre a lista/busca da DEX.
# Uniswap: explore/pools/{chain}/{endereço} (v2/v3/v4; no v4 o
# "endereço" é o poolId de 32 bytes) e positions/create com
# os endereços dos dois tokens + fee tier (v3).
# Página de pools/busca da DEX, p/ quando a fonte não traz o endereço
# da pool (DefiLlama) ou o protocolo não tem deep link confiável.
DEX_POOLS_PAGES = {
    "orca": "https://www.orca.so/pools",
    "orca-dex": "https://www.orca.so/pools",
    "raydium-clmm": "https://raydium.io/liquidity-pools/",
    "raydium-amm": "https://raydium.io/liquidity-pools/",
    "raydium": "https://raydium.io/liquidity-pools/",
    "meteora-dlmm": "https://app.meteora.ag/dlmm",
    "meteora": "https://app.meteora.ag/dlmm",
    # Aerodrome+Velodrome fundiram e viraram Aero (app.aero.xyz);
    # aerodrome.finance é legado (busca por símbolo acha pool
    # homônima vazia de outra rede). Sem endereço da pool
    # (DefiLlama), abre o app geral — nunca busca por nome.
    "aerodrome": "https://app.aero.xyz/",
    "aerodrome-v1": "https://app.aero.xyz/",
    "aerodrome-slipstream": "https://app.aero.xyz/",
    "aero-slipstream": "https://app.aero.xyz/",
    "velodrome": "https://app.aero.xyz/",
    "velodrome-slipstream": "https://app.aero.xyz/",
    "curve-dex": "https://curve.finance/dex",
    "camelot-v3": "https://app.camelot.exchange",
    "kyberswap-fairflow": "https://kyberswap.com/earn",
}
# Slug de rede do GeckoTerminal -> slug da Uniswap (explore/pools).
GECKO_TO_UNISWAP_CHAIN = {
    "robinhood": "robinhood", "polygon_pos": "polygon",
    "base": "base", "arbitrum": "arbitrum", "eth": "ethereum",
}
# Slug de rede do GeckoTerminal -> chainId EVM (deep links que
# exigem a rede explícita: Ramses ?chainId= e Aero deposit/{id}-).
GECKO_NETWORK_CHAIN_ID = {
    "robinhood": 4663, "base": 8453, "arbitrum": 42161,
    "polygon_pos": 137, "eth": 1, "optimism": 10,
    "bsc": 56, "avalanche": 43114,
}
# Redes onde a Aero opera (fusão Aerodrome+Velodrome, 2026):
# só nelas o padrão deposit/{chainId}-{pool} é usado.
AERO_CHAIN_IDS = {4663, 8453, 42161, 1, 10}


# ----------------------------------------------------------------------
# Modelo de dados: seed, migração e persistência
# ----------------------------------------------------------------------

def _new_id():
    return str(uuid.uuid4())

CHUMP_NFT_ID = "1811375"
CHUMP_POOL_ADDRESS = "0x714442e9a611f8561a7df108d6d925132937cfb8"
CHUMP_TOKEN_ADDRESS = "0x0e0d2c89a5a019fe1cf762e5e33187631dacc21b"


def chump_position(pos_id=None):
    """Posição degen CHUMP/WETH aberta em 2026-12-13 (NFT #1811375).

    Valores em USD convertidos da foto de abertura (posição exibida de
    R$ 89,48–90,00; teste degen de ~R$ 100 com reserva de gas/troco
    fora da posição). Faixa em US$/CHUMP, ticks 134800–149600.
    """
    return {
        "id": pos_id or _new_id(),
        "network": "Robinhood Chain",
        "protocol": "Uniswap V3",
        "pool": "CHUMP/WETH",
        "type": "CLMM",
        "capital_invested": 15.75,
        "fees_accumulated": 0.0007,
        "fees_collected": 0.0,
        "current_value": 15.60,
        "outside_balance_usd": 0.0,
        "fee_tier": 1.0,
        "range_min": 0.00047,
        "range_max": 0.00208,
        "current_price": 0.00099,
        "opened_at": "2026-12-13",
        "wallet_address": "0x4FACC2d8B4ED56652BF2D4b9E76e9B18749baB55",
        "notes": "NFT #1811375. Teste degen de ~R$ 100 (posição ~R$ 90 + "
                 "reserva de gas/troco). Depósito de 0,0053 ETH + "
                 "7.910,79 CHUMP; faixa aprox. US$ 0,00047–0,00208 "
                 "(ticks 134800–149600), dentro da faixa na abertura; "
                 "fees iniciais R$ 0,00414. Pool "
                 "0x714442e9a611f8561a7df108d6d925132937cfb8; token CHUMP "
                 "0x0e0d2c89a5a019fe1cf762e5e33187631dacc21b.",
        "active": True,
        "in_range_manual": True,
    }


def chump_opening_movement(pos_id):
    return {
        "id": _new_id(), "position_id": pos_id, "date": "2026-12-13",
        "action": "abertura", "amount_usd": 15.75, "fees_usd": 0.0,
        "gas_usd": 0.0, "tx_hash": "",
        "notes": "Abertura NFT #1811375: depósito de 0,0053 ETH + "
                 "7.910,79 CHUMP (posição exibida R$ 89,48–90,00). "
                 "Rota: Binance POL→ETH, saque pela Optimism e bridge "
                 "Relay para a Robinhood Chain.",
    }


def ensure_chump_position(data):
    """Adiciona a CHUMP/WETH uma única vez, sem tocar no restante.

    Idempotente: identifica a posição pelo NFT #1811375 nas notas e
    grava o marcador settings["seeded_positions"] para não recriar a
    posição caso o usuário a exclua depois. A movimentação de abertura
    só entra se ainda não existir para essa posição.
    """
    settings = data.setdefault("settings", {})
    seeded = settings.get("seeded_positions")
    if not isinstance(seeded, list):
        seeded = []
    settings["seeded_positions"] = seeded
    existing = next(
        (pos for pos in data["positions"]
         if CHUMP_NFT_ID in str(pos.get("notes") or "")
         or CHUMP_POOL_ADDRESS in str(pos.get("notes") or "").lower()),
        None,
    )
    if existing is None and CHUMP_NFT_ID not in seeded:
        existing = chump_position()
        data["positions"].append(existing)
    if existing is not None:
        has_opening = any(
            m.get("position_id") == existing["id"]
            and m.get("action") == "abertura"
            and CHUMP_NFT_ID in str(m.get("notes") or "")
            for m in data["movements"]
        )
        if not has_opening:
            data["movements"].append(chump_opening_movement(existing["id"]))
    if CHUMP_NFT_ID not in seeded:
        seeded.append(CHUMP_NFT_ID)
    return data


SOL_POSITION_MARKER = "sol-usdc-raydium-clmm-2026-12-12"


def sol_position(pos_id=None):
    """Posição SOL/USDC Raydium CLMM 0,04% (resumo de Tiago, 2026-12-13).

    REGRA DE OURO: capital_invested = US$ 40,32 (entrada original na
    AMM V4 em 2026-12-06), NUNCA os US$ 33,01 da migração para a CLMM
    em 2026-12-12 — senão o prejuízo da queda do SOL some da conta.
    Lucro real = (valor na pool + fees coletadas + saldo fora vindo da
    migração) - 40,32. Na migração: pool US$ 32,68 + fora US$ 2,60 =
    US$ 35,28, lucro real de -US$ 5,04.
    """
    return {
        "id": pos_id or _new_id(),
        "network": "Solana",
        "protocol": "Raydium CLMM",
        "pool": "SOL/USDC",
        "type": "CLMM",
        "capital_invested": 40.32,
        "fees_accumulated": 0.0485,
        "fees_collected": 0.0,
        "current_value": 32.70,
        "outside_balance_usd": 2.60,
        "fee_tier": 0.04,
        "range_min": 45.99,
        "range_max": 71.99,
        "current_price": 57.54,
        "opened_at": "2026-12-12",
        "wallet_address": "",
        "notes": "Marcador " + SOL_POSITION_MARKER + ". REGRA DE OURO: "
                 "custo base US$ 40,32 (AMM V4, 2026-12-06), nunca "
                 "US$ 33,01 da migração. Migração em 2026-12-12: saiu "
                 "da AMM V4 com US$ 32,97 (0,28 SOL + 16,42 USDC) e "
                 "entrou na CLMM 0,04% com US$ 33,01 (0,29 SOL + "
                 "16,25 USDC), faixa 45,99–71,99 (~±20% sobre "
                 "US$ 57,50), APR estimado de 7,28% na abertura; "
                 "0,03 SOL ficou fora para gas. Foto da abertura: "
                 "posição US$ 32,69, preço US$ 57,47 dentro da faixa; "
                 "Jupiter Portfolio (watch-only): total US$ 35,28 "
                 "(pool US$ 32,68 + fora US$ 2,60), fees < US$ 0,01. "
                 "Print de 2026-12-13 à noite: pending yield "
                 "US$ 0,048487, posição US$ 32,7, preço US$ 57,54, "
                 "APR exibido 2,6% (7D). Acompanhar/coletar: "
                 "Raydium > Portfolio > Harvest; total rápido: "
                 "Jupiter Portfolio watch-only. NÃO usar Krystal/Revert "
                 "para Solana; Step Finance fechou (hack) — links com "
                 "esse nome podem ser golpe.",
        "active": True,
        "in_range_manual": True,
    }


def sol_movements(pos_id):
    return [
        {"id": _new_id(), "position_id": pos_id, "date": "2026-12-06",
         "action": "abertura", "amount_usd": 40.32, "fees_usd": 0.0,
         "gas_usd": 0.0, "tx_hash": "",
         "notes": "Entrada original na Raydium AMM V4 SOL/USDC "
                  "(pool cega: taxa não aparecia). Custo base da "
                  "regra de ouro: US$ 40,32."},
        {"id": _new_id(), "position_id": pos_id, "date": "2026-12-12",
         "action": "fechamento", "amount_usd": 32.97, "fees_usd": 0.0,
         "gas_usd": 0.0, "tx_hash": "",
         "notes": "Saída da AMM V4: 0,28 SOL + 16,42 USDC. "
                  "Resultado -US$ 7,35 pela queda do SOL (~US$ 62 "
                  "para ~US$ 56-57), não por taxa."},
        {"id": _new_id(), "position_id": pos_id, "date": "2026-12-12",
         "action": "abertura", "amount_usd": 33.01, "fees_usd": 0.0,
         "gas_usd": 0.0, "tx_hash": "",
         "notes": "Abertura na Raydium CLMM SOL/USDC 0,04%: "
                  "0,29 SOL + 16,25 USDC, faixa 45,99–71,99, "
                  "APR estimado de 7,28%. Custo base continua "
                  "US$ 40,32 (regra de ouro)."},
    ]


def ensure_sol_position(data):
    """Adiciona a SOL/USDC Raydium uma única vez, sem tocar no resto."""
    settings = data.setdefault("settings", {})
    seeded = settings.get("seeded_positions")
    if not isinstance(seeded, list):
        seeded = []
    settings["seeded_positions"] = seeded
    existing = next(
        (pos for pos in data["positions"]
         if SOL_POSITION_MARKER in str(pos.get("notes") or "")),
        None,
    )
    if existing is None and SOL_POSITION_MARKER not in seeded:
        existing = sol_position()
        data["positions"].append(existing)
    if existing is not None:
        has_history = any(
            m.get("position_id") == existing["id"]
            and "regra de ouro" in str(m.get("notes") or "").lower()
            for m in data["movements"]
        )
        if not has_history:
            data["movements"].extend(sol_movements(existing["id"]))
    if SOL_POSITION_MARKER not in seeded:
        seeded.append(SOL_POSITION_MARKER)
    return data



# ----------------------------------------------------------------------
# Noite de 2026-12-14: coleta/fechamento CHUMP, rebalanceamento Polygon
# e abertura CASHCAT (migração idempotente, roda uma única vez)
# ----------------------------------------------------------------------

NIGHT_20261214_MARKER = "movimentacoes-noite-2026-12-14"
POLYGON_OLD_NFT_ID = "3007702"
POLYGON_NEW_NFT_ID = "3017083"
CASHCAT_NFT_ID = "1820393"
# Número registrado por engano até 2026-12-16 (um dígito a menos):
# apontava publicamente para outra posição (WETH/USDG 0,05%).
# O correto, confirmado por print de Tiago no Blockscout em
# 2026-12-16 (CASHCAT/ETH 0,3%, ticks -109680/-95820, mesma
# carteira), é #1820393. O antigo fica só para a migração
# reconhecer e corrigir dados já salvos sem duplicar nada.
CASHCAT_OLD_NFT_ID = "1820392"
CASHCAT_NFT_FIX_MARKER = "cashcat-nft-correcao-1820393"
CASHCAT_POOL_ADDRESS = "0xd42a491087a15e5afd51feb3606066cc152d2b09"
CASHCAT_TOKEN_ADDRESS = "0x020bfc650a365f8bb26819deaabf3e21291018b4"


def cashcat_position(pos_id=None):
    """Posição degen CASHCAT/WETH 0,3% aberta em 2026-12-14 (#1820393).

    capital_invested = US$ 17,68 é o envelope degen original que chegou
    à Robinhood Chain (0,01187 ETH em 2026-12-13), NÃO o depósito de
    US$ 20,62: o depósito já inclui o lucro/fees da CHUMP reinvestidos,
    então usar o depósito como custo apagaria esse ganho da conta.
    Pelo mesmo motivo fees_collected nasce 0 aqui: as fees da CHUMP
    (US$ 1,72) já estão dentro do principal/saldo fora — somá-las de
    novo contaria duas vezes. O histórico fica nas movimentações.
    Faixa ampla -50%/+100% sobre ~US$ 0,0477 (min/max em WETH por
    CASHCAT de 0,00001725/0,00006899 nos prints).
    """
    return {
        "id": pos_id or _new_id(),
        "network": "Robinhood Chain",
        "protocol": "Uniswap V3",
        "pool": "CASHCAT/WETH",
        "type": "CLMM",
        "capital_invested": 17.68,
        "fees_accumulated": 0.0003,
        "fees_collected": 0.0,
        "current_value": 20.62,
        "outside_balance_usd": 1.18,
        "fee_tier": 0.3,
        "range_min": 0.0239,
        "range_max": 0.0958,
        "current_price": 0.0477,
        "opened_at": "2026-12-14",
        "wallet_address": "0x4FACC2d8B4ED56652BF2D4b9E76e9B18749baB55",
        "notes": "NFT #1820393. Aberta em 2026-12-14 com o capital "
                 "degen que saiu da CHUMP: swap de 0,0075 ETH por "
                 "219,47 CASHCAT e depósito de 218,59 CASHCAT + "
                 "0,007 WETH (~US$ 20,62), faixa ampla -50%/+100% "
                 "sobre ~US$ 0,0477, dentro da faixa na abertura. "
                 "Saldo fora ~0,00085 ETH (US$ 1,18) para gas. "
                 "Custo base US$ 17,68 = envelope degen original "
                 "(0,01187 ETH que chegou à Robinhood Chain em "
                 "2026-12-13); o depósito maior já inclui lucro e "
                 "fees da CHUMP reinvestidos, por isso fees "
                 "coletadas não são somadas de novo aqui. Pool "
                 "0xd42a491087a15e5afd51feb3606066cc152d2b09; token "
                 "CASHCAT 0x020bfc650a365f8bb26819deaabf3e21291018b4 "
                 "(triado sem pausa/mint/blacklist em 2026-12-14).",
        "active": True,
        "in_range_manual": True,
    }


def _night_movement(pos_id, key, action, amount, fees=0.0, gas=0.0,
                    notes=""):
    return {
        "id": _new_id(), "position_id": pos_id, "date": "2026-12-14",
        "action": action, "amount_usd": amount, "fees_usd": fees,
        "gas_usd": gas, "tx_hash": "",
        "notes": f"[{NIGHT_20261214_MARKER}:{key}] " + notes,
    }


def apply_night_20261214(data):
    """Aplica as movimentações da noite de 2026-12-14 uma única vez.

    Idempotente pelo marcador em settings["seeded_positions"]: na
    segunda execução não duplica movimentações nem sobrescreve edições
    posteriores do usuário. Preserva ids e custo base existentes:
    - CHUMP #1811375: coleta US$ 1,72, fechamento e swap do resto;
      posição marcada inativa (histórico e fees coletadas preservados).
    - Polygon: a posição antiga #3007702 é transformada na nova
      #3017083 (mesmo id/histórico), faixa 1.299,90–1.699,40, custo
      base preservado (divergência US$ 40 vs ~US$ 43 não confirmada);
      fees coletadas de US$ 1,42 foram reinvestidas no principal e no
      saldo fora, por isso fees_collected volta a 0 sem perda no PnL
      (somar de novo contaria duas vezes; o registro fica nas
      movimentações e no card de coletado em 30 dias).
    - CASHCAT #1820393: nova posição degen (ver cashcat_position).
    - SOL/USDC: só foto nova (valor/pending yield/preço); o saldo fora
      NÃO é sobrescrito (print mostrava US$ 2,52 vs US$ 2,60
      registrados — divergência anotada nas notas).
    """
    settings = data.setdefault("settings", {})
    seeded = settings.get("seeded_positions")
    if not isinstance(seeded, list):
        seeded = []
    settings["seeded_positions"] = seeded
    if NIGHT_20261214_MARKER in seeded:
        return data

    positions = data["positions"]
    movements = data["movements"]

    def find(*needles):
        for pos in positions:
            notes = str(pos.get("notes") or "")
            if any(n in notes for n in needles):
                return pos
        return None

    def add_movement(mov):
        key = mov["notes"].split("]")[0] + "]"
        if not any(key in str(m.get("notes") or "") for m in movements):
            movements.append(mov)

    # --- CHUMP: coleta, fechamento e swap do resto -------------------
    chump = find(CHUMP_NFT_ID, CHUMP_POOL_ADDRESS)
    if chump is not None:
        chump["active"] = False
        chump["current_value"] = 0.0
        chump["fees_accumulated"] = 0.0
        chump["fees_collected"] = 1.72
        chump["outside_balance_usd"] = 0.0
        chump["current_price"] = 0.00264
        chump["in_range_manual"] = False
        chump["notes"] = (str(chump.get("notes") or "") +
            " ENCERRADA em 2026-12-14 à noite: coleta de US$ 0,67 em "
            "WETH + 412,79 CHUMP (~US$ 1,05), fechamento com principal "
            "de ~US$ 17,95 em WETH e swap do resto (948,40 CHUMP -> "
            "0,001557 ETH, US$ 2,16). Saldo degen resultante de "
            "0,016 ETH na Robinhood Chain, reaplicado na CASHCAT. "
            "CHUMP segue só no radar para reentrada em recuo "
            "~US$ 0,0018–0,0020 com volume forte.").strip()
        add_movement(_night_movement(
            chump["id"], "chump-coleta", "coleta", 1.72, fees=1.72,
            gas=0.01,
            notes="Primeira coleta CHUMP #1811375: US$ 0,67 em WETH + "
                  "412,79 CHUMP (~US$ 1,05); posição fora da faixa "
                  "por cima. Hash não registrado."))
        add_movement(_night_movement(
            chump["id"], "chump-fechamento", "fechamento", 17.95,
            notes="Fechamento CHUMP #1811375: principal ~US$ 17,95 "
                  "em WETH para a carteira. Gas não registrado "
                  "(declarado ausente, não zerado de verdade)."))
        add_movement(_night_movement(
            chump["id"], "chump-swap-resto", "rebalanceamento", 2.16,
            notes="Swap do resto: 948,40 CHUMP (troco da abertura + "
                  "fees coletadas) -> 0,001557 ETH (US$ 2,16). O "
                  "portfólio exibia US$ 4,67 inflado; o preço real "
                  "da pool era ~US$ 0,0026."))

    # --- Polygon: fecha #3007702 e reabre #3017083 na faixa nova -----
    polygon = find(POLYGON_NEW_NFT_ID, POLYGON_OLD_NFT_ID)
    if polygon is None:
        polygon = next(
            (pos for pos in positions
             if pos.get("network") == "Polygon"
             and "WETH/USDT" in str(pos.get("pool") or "")), None)
    if polygon is None:
        polygon = {
            "id": _new_id(), "network": "Polygon",
            "protocol": "Uniswap V3", "pool": "WETH/USDT0",
            "type": "CLMM", "capital_invested": 40.00,
            "wallet_address": "0x4FACC2d8B4ED56652BF2D4b9E76e9B18749baB55",
            "notes": "NFT #3007702 (posição original).",
        }
        positions.append(polygon)
    polygon.update({
        "network": "Polygon", "protocol": "Uniswap V3",
        "pool": "WETH/USDT0", "type": "CLMM",
        "fees_accumulated": 0.0, "fees_collected": 0.0,
        "current_value": 36.63, "outside_balance_usd": 2.20,
        "fee_tier": 0.05, "range_min": 1299.90, "range_max": 1699.40,
        "current_price": 1391.39, "opened_at": "2026-12-14",
        "active": True, "in_range_manual": True,
    })
    # capital_invested NÃO é sobrescrito: custo base da posição antiga
    # preservado (US$ 40 do painel; divergência vs ~US$ 43 on-chain
    # segue não confirmada por Tiago).
    polygon["notes"] = (str(polygon.get("notes") or "") +
        " REBALANCEADA em 2026-12-14 à noite: remoção de 100% da "
        "#3007702 incluindo tarifas (principal 0,027 WETH/US$ 37,01 "
        "+ fees US$ 0,68 em WETH e 0,739 USDT0, total US$ 1,42; gas "
        "US$ 0,01), swap de 0,00633 WETH (~US$ 8,80) por USDT0 "
        "(contrato 0xc2132d05…04b58e8f) e nova posição #3017083 "
        "(ticks -204620 a -201940), faixa 1.299,90–1.699,40, "
        "depósito de 0,01949 WETH + 9,53 USDT0 (~US$ 36,63), "
        "mercado a 1.391,39 dentro da faixa. Sobrou ~0,0016 WETH "
        "(~US$ 2,20) fora como reserva. Custo base preservado da "
        "posição antiga, sem resetar: divergência US$ 40 (painel) "
        "vs ~US$ 43 (depósitos on-chain) segue não confirmada. "
        "Fees coletadas foram reinvestidas no principal/saldo fora; "
        "por isso fees coletadas da posição nova começa em 0 — o "
        "histórico está nas movimentações.").strip()
    add_movement(_night_movement(
        polygon["id"], "polygon-coleta", "coleta", 1.42, fees=1.42,
        notes="Tarifas da #3007702 coletadas junto com a remoção: "
              "US$ 0,68 em WETH + 0,739 USDT0 (total US$ 1,42)."))
    add_movement(_night_movement(
        polygon["id"], "polygon-fechamento", "fechamento", 37.01,
        gas=0.01,
        notes="Remoção de 100% da #3007702 (faixa 1.446,7–1.939,19, "
              "fora do intervalo por baixo): principal 0,027 WETH "
              "(US$ 37,01). Gas US$ 0,01."))
    add_movement(_night_movement(
        polygon["id"], "polygon-swap", "rebalanceamento", 8.80,
        notes="Swap de 0,00633 WETH (~US$ 8,80) por USDT0 para a "
              "proporção da faixa nova. Gas não registrado."))
    add_movement(_night_movement(
        polygon["id"], "polygon-abertura", "abertura", 36.63,
        notes="Abertura da #3017083: 0,01949 WETH + 9,53 USDT0 "
              "(~US$ 36,63), faixa 1.299,90–1.699,40, mercado a "
              "1.391,39. Valor é o depósito (principal + fees "
              "reinvestidas), não capital novo: custo base segue o "
              "da posição antiga. Gas não registrado."))

    # --- CASHCAT: nova posição degen ---------------------------------
    cashcat = find(CASHCAT_NFT_ID, CASHCAT_OLD_NFT_ID,
                   CASHCAT_POOL_ADDRESS)
    if cashcat is None:
        cashcat = cashcat_position()
        positions.append(cashcat)
    add_movement(_night_movement(
        cashcat["id"], "cashcat-swap", "rebalanceamento", 10.38,
        notes="Swap de 0,0075 ETH (US$ 10,41) por 219,47 CASHCAT "
              "(US$ 10,38), contrato conferido 0x020b…18b4."))
    add_movement(_night_movement(
        cashcat["id"], "cashcat-abertura", "abertura", 20.62,
        notes="Abertura CASHCAT/WETH 0,3% #1820393: 218,59 "
              "CASHCAT + 0,007 WETH (~US$ 20,62), faixa ampla "
              "-50%/+100% sobre ~US$ 0,0477. Depósito inclui lucro/"
              "fees da CHUMP reinvestidos; custo base é o envelope "
              "degen original (US$ 17,68). Gas não registrado."))

    # --- SOL/USDC: só foto nova, sem sobrescrever saldo fora ---------
    sol = find(SOL_POSITION_MARKER)
    if sol is not None:
        sol["current_value"] = 32.09
        sol["fees_accumulated"] = 0.096
        sol["current_price"] = 55.62
        sol["in_range_manual"] = True
        sol["notes"] = (str(sol.get("notes") or "") +
            " Foto de 2026-12-14 à noite: posição US$ 32,09, "
            "pending yield US$ 0,096, preço US$ 55,62 dentro da "
            "faixa, sem coleta ainda. Print mostrava US$ 2,52 fora "
            "da pool, divergindo dos US$ 2,60 registrados — saldo "
            "fora mantido como estava até Tiago confirmar.").strip()

    seeded.append(NIGHT_20261214_MARKER)
    if CASHCAT_NFT_ID not in seeded:
        seeded.append(CASHCAT_NFT_ID)
    return data



def apply_cashcat_nft_correction(data):
    """Corrige o NFT da CASHCAT (#1820392 -> #1820393) uma única vez.

    Dados já salvos (Supabase/portfolio.json) trazem o número errado
    nas notas da posição e da movimentação de abertura. Esta migração
    só troca o número nas notas e registra o marcador; não cria,
    apaga nem altera valores de posição/movimentação, então rodar de
    novo não duplica nada. Se Tiago excluiu a posição, nada ressuscita.
    """
    settings = data.setdefault("settings", {})
    seeded = settings.get("seeded_positions")
    if not isinstance(seeded, list):
        seeded = []
    settings["seeded_positions"] = seeded
    if CASHCAT_NFT_FIX_MARKER in seeded:
        return data
    for pos in data.get("positions", []):
        notes = str(pos.get("notes") or "")
        if CASHCAT_OLD_NFT_ID in notes or CASHCAT_POOL_ADDRESS in notes:
            pos["notes"] = notes.replace(
                "#" + CASHCAT_OLD_NFT_ID, "#" + CASHCAT_NFT_ID)
    for mov in data.get("movements", []):
        notes = str(mov.get("notes") or "")
        if CASHCAT_OLD_NFT_ID in notes:
            mov["notes"] = notes.replace(
                "#" + CASHCAT_OLD_NFT_ID, "#" + CASHCAT_NFT_ID)
    # O marcador antigo em seeded_positions vira o novo, sem duplicar.
    settings["seeded_positions"] = [
        CASHCAT_NFT_ID if x == CASHCAT_OLD_NFT_ID else x for x in seeded]
    if CASHCAT_NFT_FIX_MARKER not in settings["seeded_positions"]:
        settings["seeded_positions"].append(CASHCAT_NFT_FIX_MARKER)
    return data



SESSION_20261225_MARKER = "sessao-aporte-2026-12-25"
APR_20261225_MARKER = "apr-atual-2026-12-25"
# APR exibido pela DEX nos prints de Tiago em 2026-12-25 (foto do dia,
# editável por posição na aba Posições; varia com volume/liquidez).
APR_20261225 = {("Polygon", "WETH/USDT"): 30.79,
                ("Solana", "SOL/USDC"): 11.94,
                ("Robinhood Chain", "CASHCAT"): 56.81}


def apply_apr_20261225(data):
    """Preenche o APR atual das três posições uma única vez (25/12).

    Idempotente pelo marcador; não sobrescreve APR já digitado por
    Tiago e, depois do marcador, edições dele nunca são revertidas.
    """
    settings = data.setdefault("settings", {})
    seeded = settings.get("seeded_positions")
    if not isinstance(seeded, list):
        seeded = []
    settings["seeded_positions"] = seeded
    if APR_20261225_MARKER in seeded:
        return data
    for pos in data.get("positions", []):
        if _f(pos.get("current_apr_pct")) > 0:
            continue
        for (network, pool_part), apr in APR_20261225.items():
            if (pos.get("network") == network
                    and pool_part in str(pos.get("pool") or "")):
                pos["current_apr_pct"] = apr
    seeded.append(APR_20261225_MARKER)
    return data


def _session_movement(pos_id, key, action, amount, fees=0.0, gas=0.0,
                      notes=""):
    return {
        "id": _new_id(), "position_id": pos_id, "date": "2026-12-25",
        "action": action, "amount_usd": amount, "fees_usd": fees,
        "gas_usd": gas, "tx_hash": "",
        "notes": f"[{SESSION_20261225_MARKER}:{key}] " + notes,
    }


def apply_session_20261225(data):
    """Registra a sessão de aporte de 2026-12-25 uma única vez.

    Idempotente pelo marcador em settings["seeded_positions"].
    Capital final é ajustado diretamente (capital antigo + aporte
    externo novo), então mesmo se Tiago já tiver lançado manualmente
    o aumento da Polygon com a caixinha de sincronizar marcada, o
    capital não soma duas vezes e a movimentação equivalente não é
    duplicada. Fees coletadas foram reinvestidas no principal, por
    isso fees_accumulated/fees_collected da posição ficam em 0 (o
    histórico fica nas movimentações de coleta).
    """
    settings = data.setdefault("settings", {})
    seeded = settings.get("seeded_positions")
    if not isinstance(seeded, list):
        seeded = []
    settings["seeded_positions"] = seeded
    if SESSION_20261225_MARKER in seeded:
        return data

    positions = data["positions"]
    movements = data["movements"]

    def find(network, pool_part):
        for pos in positions:
            if (pos.get("network") == network
                    and pool_part in str(pos.get("pool") or "")):
                return pos
        return None

    def add_movement(mov):
        key = mov["notes"].split("]")[0] + "]"
        if any(key in str(m.get("notes") or "") for m in movements):
            return
        # Movimentação equivalente lançada manualmente por Tiago
        # (mesma posição/data/ação/valor): não duplicar.
        for m in movements:
            if (m.get("position_id") == mov["position_id"]
                    and m.get("date") == mov["date"]
                    and m.get("action") == mov["action"]
                    and abs(_f(m.get("amount_usd"))
                            - mov["amount_usd"]) < 0.01):
                return
        movements.append(mov)

    def append_note(pos, text):
        notes = str(pos.get("notes") or "")
        if SESSION_20261225_MARKER not in notes:
            pos["notes"] = (notes + " " + text).strip()

    # --- Polygon: removida e reaberta na mesma faixa -----------------
    polygon = find("Polygon", "WETH/USDT")
    if polygon is not None:
        polygon.update({
            "capital_invested": 103.30, "current_value": 101.55,
            "outside_balance_usd": 1.66, "fees_accumulated": 0.0,
            "fees_collected": 0.0, "fee_tier": 0.05,
            "range_min": 1298.6, "range_max": 1699.4,
            "current_price": 1571.0, "opened_at": "2026-12-25",
            "active": True, "in_range_manual": True,
        })
        append_note(polygon,
            f"[{SESSION_20261225_MARKER}] Sessão 25/12: posição "
            "antiga removida 100% com tarifas de US$ 0,87 junto, "
            "swap de 19 USDT por WETH e reabertura na mesma faixa "
            "1298,6–1699,4 com 0,01925 WETH + 71,901735 USDT "
            "(~US$ 102,13); foto do print US$ 101,55, APR 30,79%, "
            "distribuição 30,5% WETH / 69,5% USDT0. Capital = "
            "US$ 40 antigos + US$ 63,30 de aporte novo. Saldo fora "
            "~US$ 1,66 em WETH. Fees reinvestidas, sem dupla "
            "contagem.")
        add_movement(_session_movement(
            polygon["id"], "polygon-coleta", "coleta", 0.87,
            fees=0.87, notes="Tarifas coletadas junto com a "
            "remoção de 100% e reinvestidas no novo aporte."))
        add_movement(_session_movement(
            polygon["id"], "polygon-fechamento", "fechamento", 40.50,
            gas=0.01, notes="Remoção de 100% da posição anterior "
            "(0,007 WETH + 29,54 USDT, aprox.)."))
        add_movement(_session_movement(
            polygon["id"], "polygon-aumento", "aumento", 63.30,
            gas=0.04, notes="Aporte externo novo alocado à "
            "Polygon (Cofrinho Pool + excedente da TV, via Binance "
            "Pix -> USDT -> saque rede Polygon POS). Gas total da "
            "sessão na Polygon ~US$ 0,04."))
        add_movement(_session_movement(
            polygon["id"], "polygon-swap", "rebalanceamento", 19.0,
            notes="Swap de 19 USDT por 0,01211 WETH para a "
            "proporção da faixa."))
        add_movement(_session_movement(
            polygon["id"], "polygon-abertura", "abertura", 102.13,
            gas=0.02, notes="Reabertura WETH/USDT0 0,05%: "
            "0,01925 WETH + 71,901735 USDT, faixa 1298,6–1699,4. "
            "Depósito inclui principal antigo e fees "
            "reinvestidas; capital novo é só o aumento de 63,30."))

    # --- Solana: Harvest + ponte + adição na posição existente -------
    sol = find("Solana", "SOL/USDC")
    if sol is not None:
        sol.update({
            "capital_invested": 82.52, "current_value": 77.92,
            "outside_balance_usd": 1.06, "fees_accumulated": 0.0,
            "fees_collected": 0.0, "fee_tier": 0.04,
            "range_min": 45.998521, "range_max": 71.994292,
            "current_price": 61.07, "active": True,
            "in_range_manual": True,
        })
        append_note(sol,
            f"[{SESSION_20261225_MARKER}] Sessão 25/12: Harvest "
            "de ~US$ 0,58 (0,283076 USDC + 0,004115 SOL), ponte "
            "Relay 42,2 USDT (Polygon) -> 42,11 USDC (Solana), "
            "swaps USDC->SOL para a proporção e adição na posição "
            "existente, sem fechar. Foto: US$ 77,92, APR 11,94%, "
            "idle US$ 1,06 de gas. Capital = US$ 40,32 (regra de "
            "ouro) + US$ 42,20 de aporte novo. Fees reinvestidas, "
            "sem dupla contagem.")
        add_movement(_session_movement(
            sol["id"], "solana-coleta", "coleta", 0.58, fees=0.58,
            gas=0.01, notes="Harvest Raydium: 0,283076 USDC + "
            "0,004115 SOL, reinvestido. Gas estimado ~US$ 0,01."))
        add_movement(_session_movement(
            sol["id"], "solana-aumento", "aumento", 42.20, gas=0.09,
            notes="Aporte externo novo via ponte Relay: 42,2 USDT "
            "na Polygon -> 42,11 USDC na Solana (custo ~US$ 0,09 "
            "registrado como gas/custo da ponte)."))
        add_movement(_session_movement(
            sol["id"], "solana-swap", "rebalanceamento", 14.40,
            notes="Swaps de 13,3 + 1,1 USDC por SOL para a "
            "proporção de depósito (~36% SOL / 64% USDC) e "
            "adição na posição existente."))

    # --- CASHCAT: removida e reaberta em faixa mais estreita ---------
    cashcat = find("Robinhood Chain", "CASHCAT")
    if cashcat is not None:
        cashcat.update({
            "capital_invested": 35.98, "current_value": 40.62,
            "outside_balance_usd": 1.52, "fees_accumulated": 0.0,
            "fees_collected": 0.0, "fee_tier": 0.30,
            "range_min": 0.0335, "range_max": 0.0766,
            "current_price": 0.0479, "opened_at": "2026-12-25",
            "active": True, "in_range_manual": True,
        })
        append_note(cashcat,
            f"[{SESSION_20261225_MARKER}] Sessão 25/12: posição "
            "antiga removida (265,93 CASHCAT + 0,006 ETH, tarifas "
            "de US$ 0,34 incluídas), ponte Relay 18,3 USDT -> "
            "0,0116142 ETH na Robinhood, swap de 0,0077 ETH por "
            "CASHCAT e reabertura em faixa -29,73%/+59,86% "
            "(~US$ 0,0335–0,0766), depósito ~500 CASHCAT + "
            "0,0118 ETH. Foto: US$ 40,62, APR 56,81%, "
            "distribuição 56,38% CASHCAT / 43,62% WETH. Capital "
            "= envelope degen US$ 17,68 + US$ 18,30 de aporte "
            "novo (~R$ 100). Saldo fora ~US$ 1,52. Fees "
            "reinvestidas, sem dupla contagem.")
        add_movement(_session_movement(
            cashcat["id"], "cashcat-coleta", "coleta", 0.34,
            fees=0.34, notes="Tarifas coletadas junto com a "
            "remoção (3,47 CASHCAT + WETH, US$ 0,167 + 0,173) e "
            "reinvestidas."))
        add_movement(_session_movement(
            cashcat["id"], "cashcat-fechamento", "fechamento", 22.15,
            gas=0.02, notes="Remoção de 100% da faixa ampla "
            "anterior: 265,93 CASHCAT + 0,006 ETH."))
        add_movement(_session_movement(
            cashcat["id"], "cashcat-aumento", "aumento", 18.30,
            gas=0.05, notes="Aporte externo novo (~R$ 100) via "
            "ponte Relay: 18,3 USDT na Polygon -> 0,0116142 ETH "
            "na Robinhood Chain."))
        add_movement(_session_movement(
            cashcat["id"], "cashcat-swap", "rebalanceamento", 12.08,
            notes="Swap de 0,0077 ETH por CASHCAT para a "
            "proporção da faixa nova."))
        add_movement(_session_movement(
            cashcat["id"], "cashcat-abertura", "abertura", 40.62,
            gas=0.03, notes="Reabertura CASHCAT/WETH 0,3% em "
            "-29,73%/+59,86%: ~500 CASHCAT + 0,0118 ETH. "
            "Depósito inclui principal antigo e fees "
            "reinvestidas; capital novo é só o aumento de 18,30."))

    seeded.append(SESSION_20261225_MARKER)
    return data

def seed_data():
    """Dados iniciais no estado de 2026-12-14 à noite.

    capital_invested usa US$ 40,00 (valor do painel original do usuário);
    os depósitos on-chain somam aproximadamente US$ 43 — ajuste no painel
    se quiser usar o valor on-chain.
    """
    pos_id = _new_id()
    position = {
        "id": pos_id,
        "network": "Polygon",
        "protocol": "Uniswap V3",
        "pool": "WETH/USDT0",
        "type": "CLMM",
        "capital_invested": 40.00,
        "fees_accumulated": 1.40,
        "fees_collected": 0.0,
        "current_value": 39.30,
        "outside_balance_usd": 0.0,
        "fee_tier": 0.05,
        "range_min": 1446.7,
        "range_max": 1939.19,
        "current_price": 1478.94,
        "opened_at": "2026-11-25",
        "wallet_address": "0x4FACC2d8B4ED56652BF2D4b9E76e9B18749baB55",
        "notes": "NFT #3007702. Capital de US$ 40 do painel original; "
                 "depósitos on-chain ~US$ 43. Foto de 2026-12-13.",
        "active": True,
        "in_range_manual": True,
    }
    movements = [
        {
            "id": _new_id(), "position_id": pos_id, "date": "2026-11-25",
            "action": "abertura", "amount_usd": 0.0, "fees_usd": 0.0,
            "gas_usd": 0.0,
            "tx_hash": "0x7cceddd3479f3bcd6798ab5c7fc9ab111148f9bd8f7aae9e5f028f7da7ece590",
            "notes": "Depósito de 0,006147435 WETH + 10,98 USDT0.",
        },
        {
            "id": _new_id(), "position_id": pos_id, "date": "2026-12-01",
            "action": "aumento", "amount_usd": 0.0, "fees_usd": 0.0,
            "gas_usd": 0.0,
            "tx_hash": "0x3d0696a246da0c7787474a460eaf2c8f173f65947a8080d8b675c6ddee2cedf5",
            "notes": "Depósito adicional de 0,005993844 WETH + 11,66 USDT0.",
        },
    ]
    chump = chump_position()
    movements.append(chump_opening_movement(chump["id"]))
    sol = sol_position()
    movements.extend(sol_movements(sol["id"]))
    data = {
        "positions": [position, chump, sol],
        "movements": movements,
        "favorites": [],
        "settings": {"goal_brl_per_day": 1.0, "usd_brl": DEFAULT_USD_BRL,
                     **PROJECTION_DEFAULTS,
                     "seeded_positions": [CHUMP_NFT_ID, SOL_POSITION_MARKER]},
    }
    # Seed do zero já nasce no estado atual (pós-noite de 2026-12-14):
    # CHUMP encerrada, Polygon na faixa nova, CASHCAT aberta.
    return apply_apr_20261225(apply_session_20261225(
        apply_cashcat_nft_correction(apply_night_20261214(data))))


def _f(value, default=0.0):
    """Converte para float com segurança."""
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_position(raw):
    raw = raw or {}
    outside = raw.get("outside_balance_usd")
    if outside is None and SOL_POSITION_MARKER in str(raw.get("notes") or ""):
        # Dados salvos antes deste campo existir: o saldo fora da
        # migração SOL/USDC (US$ 2,60) entra na conta da regra de
        # ouro. Se o usuário editar para outro valor (inclusive 0),
        # o valor salvo é respeitado nas próximas leituras.
        outside = 2.60
    return {
        "id": str(raw.get("id") or _new_id()),
        "network": raw.get("network") or "",
        "protocol": raw.get("protocol") or "",
        "pool": raw.get("pool") or "",
        "type": raw.get("type") or "CLMM",
        "capital_invested": _f(raw.get("capital_invested")),
        "fees_accumulated": _f(raw.get("fees_accumulated")),
        "fees_collected": _f(raw.get("fees_collected")),
        "current_value": _f(raw.get("current_value")),
        "outside_balance_usd": _f(outside),
        "fee_tier": _f(raw.get("fee_tier"), None) if raw.get("fee_tier") not in (None, "") else None,
        "current_apr_pct": _f(raw.get("current_apr_pct")),
        "range_min": _f(raw.get("range_min"), None) if raw.get("range_min") not in (None, "") else None,
        "range_max": _f(raw.get("range_max"), None) if raw.get("range_max") not in (None, "") else None,
        "current_price": _f(raw.get("current_price"), None) if raw.get("current_price") not in (None, "") else None,
        "opened_at": raw.get("opened_at") or "",
        "wallet_address": raw.get("wallet_address") or "",
        "notes": raw.get("notes") or "",
        "active": bool(raw.get("active", True)),
        "in_range_manual": bool(raw.get("in_range_manual", raw.get("in_range", False))),
    }


def normalize_movement(raw):
    raw = raw or {}
    return {
        "id": str(raw.get("id") or _new_id()),
        "position_id": str(raw.get("position_id") or ""),
        "date": raw.get("date") or "",
        "action": raw.get("action") if raw.get("action") in ACTIONS else "coleta",
        "amount_usd": _f(raw.get("amount_usd")),
        "fees_usd": _f(raw.get("fees_usd")),
        "gas_usd": _f(raw.get("gas_usd")),
        "tx_hash": raw.get("tx_hash") or "",
        "notes": raw.get("notes") or "",
    }



def _clean_url(value):
    """Link válido p/ guardar: só http/https, sem bloquear o uso."""
    url = str(value or "").strip()
    if url.lower().startswith(("http://", "https://")) and " " not in url:
        return url
    return ""


def normalize_favorite(raw):
    """Padroniza uma pool favorita (estudo), preservando o checklist."""
    raw = raw or {}
    checklist = raw.get("checklist") if isinstance(
        raw.get("checklist"), dict) else {}
    done = [s for s in checklist.get("done", []) if s in GUIDE_STEP_IDS]
    alerts = [a for a in checklist.get("alerts", [])
              if a in GUIDE_ALERT_IDS]
    status = raw.get("status") if raw.get("status") in FAVORITE_STATUSES \
        else "estudando"
    return {
        "id": str(raw.get("id") or _new_id()),
        "pair": str(raw.get("pair") or raw.get("name") or "").strip(),
        "network": str(raw.get("network") or "").strip(),
        "dex": str(raw.get("dex") or raw.get("protocol") or "").strip(),
        "fee_tier": str(raw.get("fee_tier") or "").strip(),
        "pool_link": _clean_url(raw.get("pool_link")),
        "source_link": _clean_url(raw.get("source_link")),
        "pool_address": str(raw.get("pool_address") or "").strip(),
        "token_contract": str(raw.get("token_contract") or "").strip(),
        "status": status,
        "notes": str(raw.get("notes") or ""),
        "source": raw.get("source") if raw.get("source") in FAVORITE_SOURCES
                  else "manual",
        "saved_at": str(raw.get("saved_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "checklist": {"done": list(dict.fromkeys(done)),
                      "alerts": list(dict.fromkeys(alerts))},
    }


def favorite_key(fav):
    """Identidade p/ deduplicar: endereço > link > par/rede/DEX/fee."""
    fav = normalize_favorite(fav)
    network = fav["network"].lower()
    if fav["pool_address"]:
        return f"addr:{network}:{fav['pool_address'].lower()}"
    if fav["pool_link"]:
        return f"link:{fav['pool_link'].lower()}"
    if fav["source_link"]:
        return f"source:{fav['source_link'].lower()}"
    return ("pair:" + ":".join([
        fav["pair"].lower(), network, fav["dex"].lower(),
        fav["fee_tier"].lower()]))


def add_favorite(data, raw):
    """Adiciona favorita sem duplicar. Retorna (favorita, criou?)."""
    favorites = data.setdefault("favorites", [])
    if not isinstance(favorites, list):
        favorites = data["favorites"] = []
    new = normalize_favorite(raw)
    if not new["saved_at"]:
        new["saved_at"] = date.today().isoformat()
    key = favorite_key(new)
    for existing in favorites:
        if favorite_key(existing) == key:
            # Já existe: só completa campos vazios, nunca duplica nem
            # apaga checklist/notas do estudo em andamento.
            for field in ("pair", "network", "dex", "fee_tier",
                          "pool_link", "source_link", "pool_address",
                          "token_contract", "notes", "saved_at"):
                if not existing.get(field) and new.get(field):
                    existing[field] = new[field]
            return existing, False
    favorites.append(new)
    return new, True


def favorite_from_opportunity(row, source):
    """Monta a favorita a partir de uma linha da aba Oportunidades.

    Reaproveita os links já calculados pelas funções existentes
    (dex_link/source_link, montados só de endereço da API) — nunca
    monta link novo só pelo nome do par.
    """
    row = row or {}
    today = date.today().isoformat()
    if source == "base":
        notes = (f"Salva da Base (DefiLlama) em {today}: TVL "
                 f"{fmt_usd(row.get('tvl_usd'))}, volume 24h "
                 f"{fmt_usd(row.get('volume_24h_usd'))}, APY base "
                 f"(fees) {fmt_pct(row.get('apy_base_pct'), 2)}, APY "
                 f"reward {fmt_pct(row.get('apy_reward_pct'), 2)}.")
        if row.get("pool_id"):
            notes += f" ID na DefiLlama: {row['pool_id']}."
        underlying = row.get("underlying_tokens") or []
        return normalize_favorite({
            "pair": row.get("pool"), "network": row.get("chain"),
            "dex": row.get("protocol") or row.get("project"),
            "fee_tier": row.get("fee_tier"),
            "pool_link": row.get("dex_link"),
            "source_link": row.get("source_link"),
            # A DefiLlama não traz endereço da pool: fica vazio e a
            # deduplicação usa o link da fonte (UUID da pool).
            "pool_address": row.get("address") or "",
            "token_contract": row.get("token_contract")
                              or (underlying[0] if underlying else ""),
            "source": "base", "notes": notes, "saved_at": today,
        })
    if source == "correlacionadas":
        notes = (f"Salva dos Pares Correlacionados (DefiLlama) em "
                 f"{today}: TVL {fmt_usd(row.get('tvl_usd'))}, APY "
                 f"base {fmt_pct(row.get('apy_base_pct'), 2)}, APY "
                 f"reward {fmt_pct(row.get('apy_reward_pct'), 2)}.")
        if row.get("pool_id"):
            notes += f" ID na DefiLlama: {row['pool_id']}."
        underlying = row.get("underlying_tokens") or []
        return normalize_favorite({
            "pair": row.get("pool"), "network": row.get("chain"),
            "dex": row.get("project"), "fee_tier": row.get("fee_tier"),
            "pool_link": row.get("dex_link"),
            "source_link": row.get("source_link"),
            "pool_address": row.get("address") or "",
            "token_contract": row.get("token_contract")
                              or (underlying[0] if underlying else ""),
            "source": "correlacionadas", "notes": notes,
            "saved_at": today,
        })
    if source == "acoes":
        notes = (f"Salva dos Tokens de Ações (GeckoTerminal) em "
                 f"{today}: {row.get('ticker')} "
                 f"({row.get('stock_name')}), TVL "
                 f"{fmt_usd(row.get('tvl_usd'))}, volume 24h "
                 f"{fmt_usd(row.get('volume_24h_usd'))}, APR bruto "
                 f"{'≤ ' if is_dynamic_fee_dex(row.get('dex')) else ''}"
                 f"{fmt_big_pct(row.get('fee_apr_pct'))}"
                 + (f", selo {row['risco_acao']}"
                    if row.get("risco_acao") else "")
                 + (". Fee dinâmica: APR/fees são teto teórico, "
                    "não estimativa — conferir fee real, split e "
                    "recompensas na tela da DEX"
                    if is_dynamic_fee_dex(row.get("dex")) else "")
                 + ". Conferir emissor/contrato do token de ação "
                   "e prêmio/desconto vs a ação real antes de "
                   "entrar.")
        fee_pct = row.get("fee_pct")
        return normalize_favorite({
            "pair": row.get("pool"),
            "network": row.get("network_label") or row.get("network"),
            "dex": row.get("dex"),
            "fee_tier": (f"{fee_pct:g}%"
                         + (" (dinâmica — teto)"
                            if is_dynamic_fee_dex(row.get("dex"))
                            else "")) if fee_pct is not None else "",
            "pool_link": row.get("dex_link"),
            "source_link": row.get("source_link") or row.get("link"),
            "pool_address": row.get("address"),
            "token_contract": row.get("stock_token"),
            "source": "acoes", "notes": notes, "saved_at": today,
        })
    # Radar Degen (GeckoTerminal)
    slug = str(row.get("network") or "")
    network = next((label for label, s in GECKO_NETWORKS.items()
                    if s == slug), slug)
    fee_pct = row.get("fee_pct")
    notes = (f"Salva do Radar Degen (GeckoTerminal) em {today}: "
             f"TVL {fmt_usd(row.get('tvl_usd'))}, volume 24h "
             f"{fmt_usd(row.get('volume_24h_usd'))}, APR bruto "
             f"{'≤ ' if is_dynamic_fee_dex(row.get('dex')) else ''}"
             f"{fmt_big_pct(row.get('fee_apr_pct'))}, transações 24h "
             f"{row.get('txns_24h') if row.get('txns_24h') is not None else '—'}, "
             f"idade {fmt_age(row.get('age_days'))}"
             + (f", selo {row['risco']}" if row.get("risco") else "")
             + (". Fee dinâmica: APR/fees são teto teórico, não "
                "estimativa — conferir fee real, split e "
                "recompensas na tela da DEX"
                if is_dynamic_fee_dex(row.get("dex")) else "")
             + ".")
    return normalize_favorite({
        "pair": row.get("pool"), "network": network,
        "dex": row.get("dex"),
        "fee_tier": (f"{fee_pct:g}%"
                     + (" (dinâmica — teto)"
                        if is_dynamic_fee_dex(row.get("dex"))
                        else "")) if fee_pct is not None else "",
        "pool_link": row.get("dex_link"),
        "source_link": row.get("source_link") or row.get("link"),
        "pool_address": row.get("address"),
        "token_contract": row.get("base_token"),
        "source": "degen", "notes": notes, "saved_at": today,
    })


def checklist_verdict(done, alerts):
    """Veredito simples do checklist do Guia de Análise."""
    done = [s for s in (done or []) if s in GUIDE_STEP_IDS]
    alerts = [a for a in (alerts or []) if a in GUIDE_ALERT_IDS]
    total = len(GUIDE_STEP_IDS)
    if alerts:
        return {"code": "blocked", "done": len(done), "total": total,
                "alerts": len(alerts),
                "label": "⛔ Não entrar: há sinal de alerta crítico "
                         "marcado. Resolva o alerta ou descarte a pool."}
    if len(done) >= total:
        return {"code": "ready", "done": len(done), "total": total,
                "alerts": 0,
                "label": "✅ Pronto para teste pequeno — conferindo o "
                         "print da tela com o Muse antes de assinar."}
    if done:
        return {"code": "progress", "done": len(done), "total": total,
                "alerts": 0,
                "label": f"🟡 Estudo em andamento: {len(done)} de "
                         f"{total} etapas concluídas."}
    return {"code": "not_started", "done": 0, "total": total,
            "alerts": 0,
            "label": "⚪ Estudo não iniciado: siga as etapas na ordem."}


def update_favorite_checklist(data, favorite_id, done, alerts,
                              status=None):
    """Salva progresso/alertas (e status) na favorita. True se achou."""
    for fav in data.get("favorites", []) or []:
        if fav.get("id") == favorite_id:
            fav["checklist"] = {
                "done": [s for s in (done or []) if s in GUIDE_STEP_IDS],
                "alerts": [a for a in (alerts or [])
                           if a in GUIDE_ALERT_IDS],
            }
            if status in FAVORITE_STATUSES:
                fav["status"] = status
            fav["updated_at"] = date.today().isoformat()
            return True
    return False


def migrate_data(raw):
    """Converte qualquer formato conhecido para o formato atual.

    Formato antigo: {"wallets": [{... "fees_collected" era, na prática,
    fees acumuladas, "address", "in_range"}]}.
    Formato atual: {"positions": [...], "movements": [...], "settings": {...}}.
    Nunca descarta posições existentes.
    """
    if not isinstance(raw, dict):
        raw = {}
    positions = []
    if isinstance(raw.get("positions"), list):
        positions = [normalize_position(p) for p in raw["positions"]]
    elif isinstance(raw.get("wallets"), list):
        for old in raw["wallets"]:
            old = dict(old or {})
            # No painel antigo, "fees_collected" era preenchido como
            # "Fees Acumuladas"; preservamos como acumuladas.
            old["fees_accumulated"] = old.get("fees_accumulated", old.get("fees_collected", 0))
            old["fees_collected"] = 0.0
            addr = old.get("address") or ""
            old["wallet_address"] = "" if addr == "Manual" else addr
            old["in_range_manual"] = bool(old.get("in_range", False))
            positions.append(normalize_position(old))
    movements = [normalize_movement(m) for m in raw.get("movements", [])
                 if isinstance(m, dict)] if isinstance(raw.get("movements"), list) else []
    # Favoritas (2026-12-15): dados antigos sem a chave ganham lista
    # vazia; duplicadas pela mesma identidade entram uma vez só, para
    # rodar a migração duas vezes não duplicar nada.
    favorites, seen_favorites = [], set()
    if isinstance(raw.get("favorites"), list):
        for item in raw["favorites"]:
            if not isinstance(item, dict):
                continue
            fav = normalize_favorite(item)
            key = favorite_key(fav)
            if key in seen_favorites:
                continue
            seen_favorites.add(key)
            favorites.append(fav)
    settings_raw = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
    seeded = settings_raw.get("seeded_positions")
    # Preserva qualquer outra chave já salva (não apaga edições nem
    # marcadores futuros) e completa os padrões da projeção dos
    # R$ 100 mil quando ainda não existem nos dados salvos.
    settings = dict(settings_raw)
    settings.update({
        "goal_brl_per_day": _f(settings_raw.get("goal_brl_per_day"), 1.0) or 1.0,
        "usd_brl": _f(settings_raw.get("usd_brl"), DEFAULT_USD_BRL) or DEFAULT_USD_BRL,
        "seeded_positions": [str(x) for x in seeded] if isinstance(seeded, list) else [],
    })
    for key, default in PROJECTION_DEFAULTS.items():
        settings[key] = _f(settings_raw.get(key), default) or default
    for key, default in STRATEGY_DEFAULTS.items():
        # Aqui zero pode ser valor legítimo (semente ainda zerada),
        # então não usar "or default" como na projeção.
        settings[key] = _f(settings_raw.get(key), default)
    settings["strategy_fifth_match"] = str(
        settings_raw.get("strategy_fifth_match")
        or STRATEGY_FIFTH_MATCH_DEFAULT).strip()
    # Chaves desconhecidas de topo são preservadas (não apaga nada
    # que uma versão futura ou edição manual tenha guardado).
    data = {key: value for key, value in raw.items()
            if key not in ("positions", "wallets", "movements",
                           "settings", "favorites")}
    data.update({"positions": positions, "movements": movements,
                 "settings": settings, "favorites": favorites})
    return apply_apr_20261225(apply_session_20261225(
        apply_cashcat_nft_correction(apply_night_20261214(
            ensure_sol_position(ensure_chump_position(data))))))


# ----------------------------------------------------------------------
# Armazenamento: Supabase (nuvem) ou portfolio.json local (fallback)
# ----------------------------------------------------------------------
# Com SUPABASE_URL + SUPABASE_KEY nos secrets, o estado inteiro fica
# numa única linha (id=1) da tabela portfolio_state, coluna data jsonb.
# Sem secrets, tudo funciona como antes (Colab/local). Passar `path`
# explicitamente força o arquivo local (usado nos testes e no backup).

def get_secret(name):
    """Lê um secret de st.secrets (Streamlit Cloud) ou do ambiente.

    Retorna "" se não existir. Nunca registra o valor em log/tela.
    """
    if st is not None:
        try:
            value = st.secrets.get(name, "")
            if value:
                return str(value).strip()
        except Exception:
            pass  # sem arquivo de secrets local: segue para o ambiente
    return os.environ.get(name, "").strip()


def supabase_config():
    """(url, key) do Supabase, ou None se os secrets não existirem."""
    url = get_secret("SUPABASE_URL").rstrip("/")
    key = get_secret("SUPABASE_KEY")
    if url and key:
        return url, key
    return None


def storage_label():
    """Onde os dados estão, para mostrar na tela (sem segredos)."""
    if supabase_config():
        return "banco Supabase (nuvem)"
    return f"arquivo local `{JSON_PATH}`"


def _supabase_request(method, params=None, payload=None):
    """Chama o PostgREST do Supabase. Erros viram RuntimeError limpo.

    A chave vai só no cabeçalho, do servidor Streamlit para o Supabase;
    ela nunca é enviada ao navegador de quem abre o painel.
    """
    url, key = supabase_config()
    endpoint = f"{url}/rest/v1/portfolio_state"
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if method == "POST":  # upsert na linha id=1
        headers["Prefer"] = "resolution=merge-duplicates,return=minimal"
        params = {**(params or {}), "on_conflict": "id"}
    try:
        if requests is not None:
            resp = requests.request(method, endpoint, params=params,
                                    json=payload, headers=headers,
                                    timeout=20)
            status, text = resp.status_code, resp.text
        else:  # fallback sem requests: urllib da biblioteca padrão
            from urllib.parse import urlencode
            from urllib.request import Request, urlopen
            full = endpoint + ("?" + urlencode(params) if params else "")
            body = json.dumps(payload).encode() if payload is not None else None
            req = Request(full, data=body, headers=headers, method=method)
            with urlopen(req, timeout=20) as resp:
                status, text = resp.status, resp.read().decode()
    except Exception as exc:  # rede fora, projeto pausado, DNS etc.
        raise RuntimeError(
            "Não consegui falar com o Supabase. Se o projeto gratuito "
            "ficou ~1 semana sem uso, ele pode estar pausado: abra "
            "supabase.com, entre no projeto e clique em 'Resume project'. "
            f"Detalhe técnico: {type(exc).__name__}") from exc
    if status >= 300:
        raise RuntimeError(
            f"Supabase respondeu HTTP {status} ao {method} em "
            "portfolio_state. Confira se rodou o supabase_setup.sql e se "
            "SUPABASE_URL/SUPABASE_KEY nos secrets estão corretos "
            "(a chave é a service_role, em Settings > API).")
    return json.loads(text) if text.strip() else None


def supabase_load_raw():
    """Estado bruto salvo no Supabase, ou None se a tabela está vazia."""
    rows = _supabase_request("GET", params={"id": "eq.1", "select": "data"})
    if not rows:
        return None
    data = rows[0].get("data")
    return data if isinstance(data, dict) else None


def supabase_save(data):
    """Upsert do estado inteiro na linha id=1."""
    _supabase_request("POST", payload={
        "id": 1,
        "data": data,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })


def _save_local(data, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.json")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    tmp.replace(path)  # escrita atômica: não corrompe se cair no meio


def save_data(data, path=None):
    """Salva no Supabase (se houver secrets) ou no portfolio.json.

    `path` explícito força o arquivo local. Se o Supabase falhar, o
    erro sobe (nada é gravado em outro lugar silenciosamente).
    """
    if path is None and supabase_config():
        supabase_save(data)
        return
    _save_local(data, Path(path) if path else JSON_PATH)


def _load_local(path):
    if not path.exists():
        data = seed_data()
        _save_local(data, path)
        return data
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    data = migrate_data(raw)
    if data != raw:  # houve migração/normalização: backup antes de regravar
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.stem}_backup_{stamp}.json")
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass
        _save_local(data, path)
    return data


def load_data(path=None):
    """Carrega os dados do Supabase ou do arquivo local.

    Só cria o seed (Polygon + CHUMP) se ainda não houver nada salvo.
    Migração idempotente intacta nos dois modos. Nunca sobrescreve
    dados existentes com vazio; se o Supabase estiver inacessível,
    levanta erro em vez de fingir que está tudo vazio.
    """
    if path is None and supabase_config():
        raw = supabase_load_raw()
        if raw is None:
            data = seed_data()
            supabase_save(data)
            return data
        data = migrate_data(raw)
        if data != raw:
            supabase_save(data)
        return data
    return _load_local(Path(path) if path else JSON_PATH)


# ----------------------------------------------------------------------
# Cálculos puros (testáveis sem Streamlit)
# ----------------------------------------------------------------------

def parse_date(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def position_age_days(position, movements=None, today=None):
    today = today or date.today()
    opened = parse_date(position.get("opened_at"))
    if opened is None and movements:
        dates = [parse_date(m.get("date")) for m in movements
                 if m.get("position_id") == position.get("id")]
        dates = [d for d in dates if d]
        opened = min(dates) if dates else None
    if opened is None:
        return None
    return max((today - opened).days, 1)


def position_fees_total(position):
    return _f(position.get("fees_accumulated")) + _f(position.get("fees_collected"))


def position_patrimony(position):
    """Principal na pool + saldo fora dela + fees pendentes/coletadas.

    O saldo fora (troco/reserva que veio do capital investido, ex.:
    os US$ 2,60 da migração SOL/USDC) faz parte do patrimônio e do
    PnL — sem ele, o prejuízo parece maior do que é.
    """
    return (_f(position.get("current_value"))
            + _f(position.get("outside_balance_usd"))
            + position_fees_total(position))


def position_net_result(position):
    return position_patrimony(position) - _f(position.get("capital_invested"))


def position_roi_pct(position):
    capital = _f(position.get("capital_invested"))
    if capital <= 0:
        return None
    return position_net_result(position) / capital * 100.0


def in_range(position):
    """True/False pelo preço atual vs faixa; fallback manual se faltar dado."""
    price = position.get("current_price")
    lo, hi = position.get("range_min"), position.get("range_max")
    if price is not None and lo is not None and hi is not None:
        return lo <= price <= hi
    return bool(position.get("in_range_manual"))


def range_distances_pct(position):
    """Distância % do preço atual até sair da faixa (negativo = já fora)."""
    price = position.get("current_price")
    lo, hi = position.get("range_min"), position.get("range_max")
    if not price or lo is None or hi is None or price <= 0:
        return None, None
    return (price - lo) / price * 100.0, (hi - price) / price * 100.0


MIN_FEE_AGE_DAYS = 7  # piso de idade p/ estimativa não inflar posição nova


def fees_per_day(positions, movements=None, today=None):
    """Estimativa de fees/dia: fees totais / idade, com piso de 7 dias.

    Sem o piso, uma posição de 1 dia com US$ 0,53 de fees pareceria
    render US$ 0,53/dia para sempre e a meta pareceria atingida no
    primeiro dia. Fees pendentes contam (são suas, só não coletadas),
    mas o valor em USD varia com o preço dos tokens até a coleta.
    """
    total = 0.0
    for pos in positions:
        if not pos.get("active", True):
            continue
        age = position_age_days(pos, movements, today)
        if age:
            total += position_fees_total(pos) / max(age, MIN_FEE_AGE_DAYS)
    return total


def fees_per_day_apr(positions):
    """Fees/dia estimadas pelo APR atual de cada posição ativa.

    soma(valor_atual * APR/365). Não zera após coleta/reabertura
    (diferente da média histórica, que depende das fees acumuladas
    na posição). É estimativa pelo APR de vitrine da DEX: varia com
    volume, liquidez, tempo na faixa e preço dos tokens.
    """
    total = 0.0
    for pos in positions or []:
        if not pos.get("active", True):
            continue
        apr = _f(pos.get("current_apr_pct"))
        if apr > 0:
            total += _f(pos.get("current_value")) * apr / 100.0 / 365.0
    return total


def weighted_apr_pct(positions):
    """APR médio ponderado pelo valor atual das posições ativas com APR."""
    value = sum(_f(p.get("current_value")) for p in positions or []
                if p.get("active", True)
                and _f(p.get("current_apr_pct")) > 0)
    if value <= 0:
        return 0.0
    return fees_per_day_apr(positions) * 365.0 / value * 100.0


def collected_by_day(movements, days=None, today=None):
    """Fees coletadas somadas por dia [(data, US$)], dias zerados inclusos.

    Fonte: movimentações tipo "coleta" registradas no painel (manual
    ou migração) — o painel não lê a blockchain sozinho, então a
    barra de um dia só aparece depois que a coleta é registrada.
    days=None: desde a primeira coleta até hoje.
    """
    today = today or date.today()
    by_day = {}
    for mov in movements or []:
        if mov.get("action") != "coleta":
            continue
        when = parse_date(mov.get("date"))
        if when and when <= today:
            by_day[when] = by_day.get(when, 0.0) + _f(mov.get("fees_usd"))
    if days:
        start = today - timedelta(days=days - 1)
    elif by_day:
        start = min(by_day)
    else:
        return []
    if (today - start).days > 366:  # histórico longo: só dias com coleta
        return sorted(by_day.items())
    out, cur = [], start
    while cur <= today:
        out.append((cur, round(by_day.get(cur, 0.0), 6)))
        cur += timedelta(days=1)
    return out


# Cores fixas por pool nas barras empilhadas de coletas: a mesma pool
# mantém a mesma cor em qualquer período, para a legenda ser legível.
COLLECTION_POOL_COLORS = [
    ("CHUMP", "#e74c3c"),      # vermelho — degen encerrada
    ("CASHCAT", "#f39c12"),    # âmbar — degen atual
    ("SOL/USDC", "#2ecc71"),   # verde — Solana
    ("WETH/USDT", "#4a90d9"),  # azul — Polygon
]
COLLECTION_FALLBACK_COLORS = ["#9b59b6", "#1abc9c", "#e67e22",
                              "#95a5a6", "#fd79a8", "#00cec9"]


def collection_pool_label(position):
    """Nome da pool para legenda/tooltip: "Rede · PAR"."""
    if not position:
        return "Pool não identificada"
    pool = str(position.get("pool") or "Pool").strip()
    network = str(position.get("network") or "").strip()
    return f"{network} · {pool}" if network else pool


def collection_kind(notes):
    """Tipo da coleta inferido da observação da movimentação."""
    text = str(notes or "").lower()
    if "harvest" in text:
        return "Harvest (coleta separada, sem remover a liquidez)"
    if "junto com a remoção" in text or "junto com remoção" in text \
            or "remoção de 100%" in text:
        return "Junto com a remoção da posição"
    return "Coleta separada"


def collected_segments(movements, positions, days=None, today=None):
    """Uma linha por coleta registrada, para barras empilhadas por pool.

    Retorna lista de dicts {date, pool, value, kind, day_total}
    ordenada por data. Cada coleta é um segmento: coletas de pools
    diferentes no mesmo dia NÃO são fundidas numa barra só (foi o que
    gerou a leitura errada de "coleta de US$ 3,14" em 14/12/2026, que
    era CHUMP US$ 1,72 + Polygon US$ 1,42). Inclui posições inativas
    (ex.: CHUMP encerrada), por isso recebe todas as posições.
    days=None: todo o histórico; senão, últimos `days` dias.
    """
    today = today or date.today()
    start = today - timedelta(days=days - 1) if days else None
    by_id = {p.get("id"): p for p in positions or []}
    segments = []
    for mov in movements or []:
        if mov.get("action") != "coleta":
            continue
        when = parse_date(mov.get("date"))
        value = _f(mov.get("fees_usd"))
        if not when or when > today or value <= 0:
            continue
        if start and when < start:
            continue
        segments.append({
            "date": when,
            "pool": collection_pool_label(by_id.get(mov.get("position_id"))),
            "value": round(value, 6),
            "kind": collection_kind(mov.get("notes")),
        })
    totals = {}
    for seg in segments:
        totals[seg["date"]] = totals.get(seg["date"], 0.0) + seg["value"]
    for seg in segments:
        seg["day_total"] = round(totals[seg["date"]], 6)
    segments.sort(key=lambda s: (s["date"], s["pool"]))
    return segments


def collection_color_scale(pool_labels):
    """(domínio, cores) do Altair com cor fixa por pool conhecida."""
    domain, colors, fallback = [], [], 0
    for label in pool_labels:
        if label in domain:
            continue
        domain.append(label)
        color = next((c for key, c in COLLECTION_POOL_COLORS
                      if key in label), None)
        if color is None:
            color = COLLECTION_FALLBACK_COLORS[
                fallback % len(COLLECTION_FALLBACK_COLORS)]
            fallback += 1
        colors.append(color)
    return domain, colors


def collected_last_days(movements, days=30, today=None):
    today = today or date.today()
    since = today - timedelta(days=days)
    total = 0.0
    for mov in movements or []:
        if mov.get("action") != "coleta":
            continue
        when = parse_date(mov.get("date"))
        if when and since <= when <= today:
            total += _f(mov.get("fees_usd"))
    return total


def capital_needed_for_goal(goal_usd_per_day, fees_day_usd, capital_usd):
    """Capital necessário mantendo a mesma taxa de fees/capital atual."""
    if fees_day_usd <= 0 or capital_usd <= 0 or goal_usd_per_day <= 0:
        return None
    rate = fees_day_usd / capital_usd
    return goal_usd_per_day / rate

def projection_months_to_goal(initial_brl, monthly_brl, annual_rate_pct,
                              goal_brl, max_months=600):
    """Meses até atingir a meta com aporte mensal e juros compostos.

    Taxa mensal equivalente: (1 + taxa anual) ** (1/12) - 1. A cada mês
    o saldo rende e depois entra o aporte. Retorna None se a meta não
    for atingida em max_months (ex.: taxa e aporte zerados).
    Conferência (R$ 1.000 + R$ 300/mês -> R$ 100 mil): 14% a.a. = 138
    meses (11a6m), 30% a.a. = 94 meses (7a10m), 50% a.a. = 72 (6a).
    """
    balance = _f(initial_brl)
    monthly = max(_f(monthly_brl), 0.0)
    goal = _f(goal_brl)
    if goal <= 0:
        return None
    if balance >= goal:
        return 0
    rate = _f(annual_rate_pct) / 100.0
    monthly_rate = (1.0 + rate) ** (1.0 / 12.0) - 1.0 if rate > -1.0 else -1.0
    for month in range(1, max_months + 1):
        balance = balance * (1.0 + monthly_rate) + monthly
        if balance >= goal:
            return month
    return None


def projection_curve(initial_brl, monthly_brl, annual_rate_pct, months):
    """Saldo mês a mês (mês 0 = valor inicial), lista com months+1 itens."""
    balance = _f(initial_brl)
    monthly = max(_f(monthly_brl), 0.0)
    rate = _f(annual_rate_pct) / 100.0
    monthly_rate = (1.0 + rate) ** (1.0 / 12.0) - 1.0 if rate > -1.0 else -1.0
    curve = [balance]
    for _ in range(max(int(months), 0)):
        balance = balance * (1.0 + monthly_rate) + monthly
        curve.append(balance)
    return curve


def format_months_pt(months):
    """138 -> '11 anos e 6 meses'; None -> 'não atinge no horizonte'."""
    if months is None:
        return "não atinge em 50 anos"
    if months <= 0:
        return "já atingida"
    years, rest = divmod(int(months), 12)
    parts = []
    if years:
        parts.append(f"{years} ano" + ("s" if years > 1 else ""))
    if rest:
        parts.append(f"{rest} " + ("meses" if rest > 1 else "mês"))
    return " e ".join(parts)



def projection_config(data):
    # Configuração da projeção com os padrões completando o que
    # ainda não foi salvo/editado pelo usuário.
    settings = (data or {}).get("settings") or {}
    return {key: _f(settings.get(key), default) or default
            for key, default in PROJECTION_DEFAULTS.items()}


def goal_card_summary(data):
    # Números do card fixo "Caminho para os R$ 100 mil" no topo do
    # painel (visível em todas as abas). Tudo sai dos dados atuais:
    # patrimônio das posições ativas x câmbio do painel + ajustes da
    # projeção salvos em settings. Nada aqui é promessa de prazo.
    cfg = projection_config(data)
    settings = (data or {}).get("settings") or {}
    usd_brl = _f(settings.get("usd_brl"), DEFAULT_USD_BRL) or DEFAULT_USD_BRL
    positions = [p for p in (data or {}).get("positions", [])
                 if isinstance(p, dict) and p.get("active", True)]
    patrimony_usd = sum(position_patrimony(p) for p in positions)
    current_brl = max(patrimony_usd, 0.0) * usd_brl
    goal = cfg["projection_goal_brl"]
    monthly = cfg["projection_monthly_brl"]
    milestones = [m for m in GOAL_MILESTONES_BRL if m < goal] + [goal]
    scenarios = []
    for label, rate in [
            ("Tradicional bom", cfg["projection_rate_traditional_pct"]),
            ("Pools pé no chão", cfg["projection_rate_pools_pct"]),
            ("Pools anos bons", cfg["projection_rate_pools_good_pct"])]:
        scenarios.append({
            "label": label, "rate_pct": rate,
            "months": projection_months_to_goal(current_brl, monthly,
                                                rate, goal),
        })
    return {
        "cfg": cfg, "usd_brl": usd_brl,
        "patrimony_usd": patrimony_usd, "current_brl": current_brl,
        "goal_brl": goal, "monthly_brl": monthly,
        "pct_goal": current_brl / goal * 100.0 if goal > 0 else 0.0,
        "missing_brl": max(goal - current_brl, 0.0),
        "milestones": milestones,
        "next_milestone_brl": next(
            (m for m in milestones if m > current_brl), None),
        "scenarios": scenarios,
    }


def strategy_cycle_summary(data):
    """Resumo do ciclo 4+1 para o card fixo no topo do painel.

    A quinta pool é identificada por um trecho editável do nome/par
    (padrão CASHCAT). As demais posições ativas contam como
    principais. Para a meta da quinta entram valor atual + fees
    pendentes; fees já coletadas e saldo fora ficam fora dessa
    conta para não inflar o progresso da manobra.
    """
    settings = (data or {}).get("settings") or {}
    cfg = {key: _f(settings.get(key), default)
           for key, default in STRATEGY_DEFAULTS.items()}
    fifth_match = str(settings.get("strategy_fifth_match")
                      or STRATEGY_FIFTH_MATCH_DEFAULT).strip().upper()
    positions = [p for p in (data or {}).get("positions", [])
                 if isinstance(p, dict) and p.get("active", True)]

    def is_fifth(position):
        if not fifth_match:
            return False
        haystack = " ".join(str(position.get(key) or "") for key in
                            ("name", "pair", "token0", "token1", "notes"))
        return fifth_match in haystack.upper()

    fifth = next((p for p in positions if is_fifth(p)), None)
    mains = [p for p in positions if p is not fifth]
    main_total_usd = sum(position_patrimony(p) for p in mains)
    fifth_value_usd = 0.0
    if fifth:
        fifth_value_usd = (_f(fifth.get("current_value"))
                           + _f(fifth.get("fees_accumulated")))
    target_usd = max(cfg["strategy_fifth_target_usd"], 0.0)
    seed_target_usd = max(cfg["strategy_seed_target_usd"], 0.0)
    seed_accumulated_usd = max(cfg["strategy_seed_accumulated_usd"], 0.0)
    main_target_count = max(int(cfg["strategy_main_target_count"]), 1)
    if fifth:
        stage = (f"Formando a {len(mains) + 1}ª principal"
                 if len(mains) < main_target_count
                 else "Quinta crescendo para reforçar a base")
        progress_pct = (fifth_value_usd / target_usd * 100.0
                        if target_usd > 0 else 0.0)
        missing_usd = max(target_usd - fifth_value_usd, 0.0)
        next_move = (
            f"Ao chegar a {fmt_usd(target_usd)}, fechar a quinta e "
            + (f"criar a {len(mains) + 1}ª principal."
               if len(mains) < main_target_count
               else "reforçar uma principal."))
    else:
        stage = "Quinta zerada · formando a semente"
        progress_pct = (seed_accumulated_usd / seed_target_usd * 100.0
                        if seed_target_usd > 0 else 0.0)
        missing_usd = max(seed_target_usd - seed_accumulated_usd, 0.0)
        next_move = (f"Juntar {fmt_usd(seed_target_usd)} de taxas das "
                     "principais para criar a nova quinta.")
    return {
        "cfg": cfg,
        "fifth": fifth,
        "fifth_name": (str(fifth.get("name") or fifth.get("pair")
                           or fifth_match) if fifth else "Quinta zerada"),
        "fifth_value_usd": fifth_value_usd,
        "target_usd": target_usd,
        "seed_target_usd": seed_target_usd,
        "seed_accumulated_usd": seed_accumulated_usd,
        "accumulated_new_brl": max(cfg["strategy_accumulated_new_brl"], 0.0),
        "mains": mains,
        "main_count": len(mains),
        "main_target_count": main_target_count,
        "main_total_usd": main_total_usd,
        "stage": stage,
        "progress_pct": progress_pct,
        "missing_usd": missing_usd,
        "next_move": next_move,
    }


def clmm_range_metrics(capital, price, range_min, range_max):
    """Métricas de uma faixa CLMM para um capital e preço dados.

    Retorna liquidez L (intensidade de coleta), composição em % do
    token volátil (ex.: WETH) e do estável, e distâncias de saída.
    Matemática padrão Uniswap V3:
      x = L(1/sqrt(P) - 1/sqrt(Pb));  y = L(sqrt(P) - sqrt(Pa))
    """
    if capital <= 0 or price <= 0 or range_min <= 0 or range_max <= range_min:
        return None
    sp, sa, sb = math.sqrt(price), math.sqrt(range_min), math.sqrt(range_max)
    if price <= range_min:
        # 100% token volátil
        denom = (1.0 / sa - 1.0 / sb) * price
        volatile_share = 100.0
    elif price >= range_max:
        # 100% estável
        denom = sb - sa
        volatile_share = 0.0
    else:
        denom = 2.0 * sp - price / sb - sa
        x_value = (1.0 / sp - 1.0 / sb) * price
        volatile_share = x_value / denom * 100.0 if denom else 0.0
    if denom <= 0:
        return None
    liquidity = capital / denom
    return {
        "liquidity": liquidity,
        "volatile_pct": volatile_share,
        "stable_pct": 100.0 - volatile_share,
        "downside_pct": (1.0 - range_min / price) * 100.0,
        "upside_pct": (range_max / price - 1.0) * 100.0,
        "in_range": range_min <= price <= range_max,
    }


# ----------------------------------------------------------------------
# Helpers de leitura das APIs públicas (GeckoTerminal/DefiLlama)
# ----------------------------------------------------------------------


def _extract_pool_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "items", "pools", "results", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                nested = _extract_pool_list(value)
                if nested:
                    return nested
    return []



def _is_evm_address(value):
    return bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", str(value or "")))


def _is_evm_pool_id(value):
    return bool(re.fullmatch(r"0x[0-9a-fA-F]{64}", str(value or "")))


def _is_solana_address(value):
    return bool(re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}",
                             str(value or "")))



# ----------------------------------------------------------------------
# Base (DefiLlama Yields): pools grandes/estabelecidas
# ----------------------------------------------------------------------
# Substituiu a BaniPool em 2026-12-16 à noite: ela ficou fora do ar/
# instável (Error 1033 em 2026-12-15 e timeout na conferência de
# 2026-12-16) e o painel não pode depender dela. Fonte nova: a mesma
# API pública e sem chave da DefiLlama Yields já usada nos Pares
# Correlacionados, verificada ao vivo em 2026-12-16 (HTTP 200,
# ~15 mil pools). Campos que existem de fato: chain, project,
# symbol, tvlUsd, apyBase (fees), apyReward (incentivo, pode vir
# nulo), apyBase7d, volumeUsd1d, volumeUsd7d, poolMeta (fee tier
# quando informado), underlyingTokens (endereços dos tokens),
# ilRisk, exposure, stablecoin, outlier e pool (UUID da DefiLlama).
# O que ela NÃO traz: endereço da pool. Por isso "Ver fonte" abre a
# página da pool na DefiLlama e "Abrir pool" só existe onde há
# padrão verificado a partir dos endereços dos tokens (Uniswap v3)
# ou página de pools da DEX — nunca link montado pelo nome do par.
#
# Filtro "base": pool multi-token estabelecida, TVL e volume 24h
# mínimos relevantes (editáveis na tela; preset Base segura usa
# TVL >= US$ 1 mi), redes baratas por padrão (Ethereum só se
# escolhida à mão, pelo gas), APY de fees (apyBase) entre 0 e o
# teto BASE_MAX_APY_BASE_PCT para não trazer APR absurdo de pool
# minúscula, sem outlier e sem vault de token único disfarçado.
# APY reward fica em coluna separada e NÃO entra no fees/dia.

def normalize_defillama_base(payload, chains=None, min_tvl=100_000.0,
                             min_volume=100_000.0,
                             max_apy_base_pct=None):
    """Filtra/padroniza pools da camada Base da DefiLlama Yields."""
    chains = list(chains) if chains else list(BASE_CHEAP_CHAINS)
    cap = (BASE_MAX_APY_BASE_PCT if max_apy_base_pct is None
           else max_apy_base_pct)
    pools = payload.get("data") if isinstance(payload, dict) else payload
    rows = []
    for pool in pools or []:
        if not isinstance(pool, dict):
            continue
        if pool.get("exposure") != "multi":
            continue
        chain = str(pool.get("chain") or "")
        if chain not in chains:
            continue
        project = str(pool.get("project") or "")
        if project in BASE_EXCLUDE_PROJECTS:
            continue
        symbol = str(pool.get("symbol") or "")
        if _is_degenerate_pair(symbol):
            continue
        tvl = _f(pool.get("tvlUsd"), None)
        if tvl is None or tvl < (min_tvl or 0):
            continue
        volume = _f(pool.get("volumeUsd1d"), None)
        if volume is None or volume < (min_volume or 0):
            continue
        apy_base = _f(pool.get("apyBase"), None)
        if apy_base is None or apy_base <= 0 or apy_base > cap:
            continue
        if pool.get("outlier"):
            continue
        apy_reward = _f(pool.get("apyReward"), None)
        underlying = [str(t) for t in (pool.get("underlyingTokens") or [])
                      if t]
        rows.append({
            "pool": symbol.replace("-", "/"),
            "protocol": project,
            "project": project,
            "chain": chain,
            "fee_tier": str(pool.get("poolMeta") or ""),
            "tvl_usd": tvl,
            "volume_24h_usd": volume,
            "volume_7d_usd": _f(pool.get("volumeUsd7d"), None),
            "volume_tvl": (volume / tvl) if tvl else None,
            "apy_base_pct": apy_base,
            "apy_reward_pct": apy_reward,
            "apy_total_pct": _f(pool.get("apy"), None),
            "apy_base_7d_pct": _f(pool.get("apyBase7d"), None),
            # Compatibilidade com a leitura antiga da Base:
            # fee_apr é fração (0.387 = 38,7%), só fees, sem reward.
            "fee_apr": apy_base / 100.0,
            "reward_dominates": bool(
                apy_reward and apy_reward > max(apy_base, 0.0)),
            "il_risk": str(pool.get("ilRisk") or ""),
            "stablecoin": bool(pool.get("stablecoin")),
            "pool_id": str(pool.get("pool") or ""),
            "underlying_tokens": underlying,
            "token_contract": underlying[0] if underlying else "",
            # A DefiLlama não traz o endereço da pool — fica vazio,
            # nunca inventado a partir do nome do par.
            "address": "",
            "dex_link": defillama_dex_link(
                project, chain, pool.get("poolMeta"), underlying),
            "source_link": defillama_source_link(pool.get("pool")),
        })
    return rows


def base_metrics(row, aporte_brl, usd_brl=DEFAULT_USD_BRL):
    """Fees/dia estimadas p/ o aporte (só APY base/fees, sem reward).

    fees/dia (R$) = aporte x apyBase/100/365. Foto anualizada do
    ritmo recente: supõe manter o volume e ficar dentro da faixa;
    não desconta IL, queda do token nem custos de montar/coletar/
    desmontar. APY reward é incentivo temporário e fica fora.
    """
    aporte = max(_f(aporte_brl, 0.0) or 0.0, 0.0)
    rate = _f(usd_brl, DEFAULT_USD_BRL) or DEFAULT_USD_BRL
    aporte_usd = aporte / rate if rate else 0.0
    tvl = row.get("tvl_usd") or 0.0
    apy_base = row.get("apy_base_pct")
    return {
        "fees_day_brl": (aporte * apy_base / 100.0 / 365.0
                         if apy_base is not None else None),
        "share_pct": (aporte_usd / (tvl + aporte_usd) * 100.0
                      if tvl + aporte_usd else None),
        "capital_for_1_brl_day": (36500.0 / apy_base
                                  if apy_base and apy_base > 0 else None),
    }


def fetch_defillama_base(chains=None, min_tvl=100_000.0,
                         min_volume=100_000.0):
    """Pools da camada Base via DefiLlama Yields (público, sem chave)."""
    return normalize_defillama_base(
        _fetch_defillama_payload(), chains, min_tvl, min_volume)


def _cached_fetch_base(chains_key, min_tvl, min_volume):
    chains = list(chains_key) if chains_key else None
    return normalize_defillama_base(
        _cached_defillama_payload(), chains, min_tvl, min_volume)


if st is not None:
    _cached_fetch_base = st.cache_data(
        ttl=600, show_spinner=False)(_cached_fetch_base)


# ----------------------------------------------------------------------
# Radar Degen (GeckoTerminal): pools pequenas e APR extremo
# ----------------------------------------------------------------------
# A camada Base recorta pools grandes, então o APY de fees dela
# raramente passa de ~50%. Pools pequenas (TVL de poucos milhares)
# podem mostrar APR de
# milhares de % porque APR = volume x fee x 365 / TVL: TVL minúsculo
# infla o número. O GeckoTerminal lista essas pools; aqui estimamos o
# APR só quando o fee tier aparece no nome da pool (ex.: "WETH / USDG
# 0.01%"). Fee dinâmica/hook (comum em Uniswap V4) não aparece no nome:
# nesses casos o APR fica "desconhecido", nunca inventado.

def parse_fee_pct_from_name(name):
    """Extrai o fee tier (%) do nome da pool, ex.: 'PONS / WETH 0.3%' -> 0.3."""
    if not name:
        return None
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*%", str(name))
    if not matches:
        return None
    fee = _f(matches[-1], None)
    if fee is None or fee <= 0 or fee > 50:
        return None
    return fee


def _pool_age_days(created_at, now=None):
    if not created_at:
        return None
    try:
        created = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    now = now or datetime.now(created.tzinfo)
    return max((now - created).total_seconds() / 86400.0, 0.0)


def normalize_geckoterminal(payload, network_slug):
    """Padroniza a resposta do GeckoTerminal (JSON:API) em dicts simples."""
    rows = []
    for pool in _extract_pool_list(payload):
        if not isinstance(pool, dict):
            continue
        attrs = pool.get("attributes") if isinstance(
            pool.get("attributes"), dict) else pool
        name = str(attrs.get("name") or "—")
        tvl = _f(attrs.get("reserve_in_usd"), None)
        volume = _f((attrs.get("volume_usd") or {}).get("h24"), None) \
            if isinstance(attrs.get("volume_usd"), dict) else None
        change = _f((attrs.get("price_change_percentage") or {}).get("h24"),
                    None) if isinstance(
                        attrs.get("price_change_percentage"), dict) else None
        txns = None
        tx = attrs.get("transactions")
        if isinstance(tx, dict) and isinstance(tx.get("h24"), dict):
            buys = _f(tx["h24"].get("buys"), 0) or 0
            sells = _f(tx["h24"].get("sells"), 0) or 0
            txns = int(buys + sells)
        dex = "—"
        rel = pool.get("relationships")
        if isinstance(rel, dict):
            dex_data = (rel.get("dex") or {}).get("data") or {}
            dex = str(dex_data.get("id") or "—")
        address = str(attrs.get("address") or "")
        fee_pct = parse_fee_pct_from_name(name)
        base_token = _gecko_token_address(rel, "base_token", network_slug)
        quote_token = _gecko_token_address(rel, "quote_token", network_slug)
        fees_24h = (volume * fee_pct / 100.0) if (
            volume is not None and fee_pct is not None) else None
        apr_pct = (fees_24h * 365.0 / tvl * 100.0) if (
            fees_24h is not None and tvl) else None
        rows.append({
            "pool": name,
            "dex": dex,
            "network": network_slug,
            "address": address,
            "fee_pct": fee_pct,
            "tvl_usd": tvl,
            "volume_24h_usd": volume,
            "volume_tvl": (volume / tvl) if (volume is not None and tvl) else None,
            "fees_24h_usd": fees_24h,
            "fee_apr_pct": apr_pct,
            "change_24h_pct": change,
            "txns_24h": txns,
            "age_days": _pool_age_days(attrs.get("pool_created_at")),
            "created_at": attrs.get("pool_created_at"),
            "base_token": base_token,
            "quote_token": quote_token,
            "dex_link": gecko_dex_link(dex, network_slug, address,
                                       base_token, quote_token, fee_pct),
            "source_link": (f"https://www.geckoterminal.com/"
                            f"{network_slug}/pools/{address}")
                           if address else None,
            "link": (f"https://www.geckoterminal.com/{network_slug}"
                     f"/pools/{address}") if address else "",
        })
    return rows


def _gecko_token_address(rel, key, network_slug):
    """Endereço do token em relationships (id = "{rede}_{endereço}")."""
    data = ((rel or {}).get(key) or {}).get("data") or {}
    raw = str(data.get("id") or "")
    prefix = f"{network_slug}_"
    if raw.startswith(prefix):
        return raw[len(prefix):]
    return raw.rsplit("_", 1)[-1] if "_" in raw else ""


def gecko_dex_link(dex, network_slug, address, base_token=None,
                   quote_token=None, fee_pct=None):
    """Link direto p/ a pool na DEX a partir dos dados do GeckoTerminal.

    Só endereço vindo da API, nunca o nome do par. Uniswap v2/v3/v4
    (ids variam: uniswap-v3-robinhood, uniswap_v3_polygon_pos...):
    v3 com os dois tokens + fee padrão abre a criação de posição já
    na pool existente; senão abre a página da pool exata em
    explore/pools/{chain}/{endereço} (no v4, o poolId).
    Ramses (verificado 2026-12-19): ramses.xyz/liquidity/{pool}
    ?chainId={rede} — sem o chainId cai em outra rede vazia; a
    fee exibida lá é dinâmica e pode diferir da classificação do
    GeckoTerminal, a identidade é endereço+chainId.
    Aero/Aerodrome/Velodrome Slipstream (verificado 2026-12-19):
    app.aero.xyz/deposit/{chainId}-{pool} nas redes da Aero;
    aerodrome.finance é legado e nunca é usado.
    Raydium, Meteora, Orca e Camelot: página de pools da DEX.
    Demais DEXes (PumpSwap, QuickSwap, PancakeSwap, Pons,
    Long...): None — célula vazia, só o link da fonte.
    """
    dex = str(dex or "").lower()
    address = str(address or "")
    chain = GECKO_TO_UNISWAP_CHAIN.get(str(network_slug or ""))
    if dex.startswith("uniswap") and chain:
        if "v3" in dex and fee_pct is not None:
            tokens = [t for t in (base_token, quote_token)
                      if _is_evm_address(t)
                      and int(t, 16) != 0]
            tick_spacing = {100: 1, 500: 10, 3000: 60, 10000: 200}
            fee_amount = int(round(fee_pct * 10000))
            if len(tokens) == 2 and fee_amount in tick_spacing:
                from urllib.parse import quote
                fee_json = quote(
                    '{"feeAmount":%d,"tickSpacing":%d,"isDynamic":false}'
                    % (fee_amount, tick_spacing[fee_amount]), safe="")
                return ("https://app.uniswap.org/positions/create"
                        f"?currencyA={tokens[0]}&currencyB={tokens[1]}"
                        f"&chain={chain}&fee={fee_json}&step=1")
        if _is_evm_address(address) or _is_evm_pool_id(address):
            return (f"https://app.uniswap.org/explore/pools/"
                    f"{chain}/{address}")
        return None
    chain_id = GECKO_NETWORK_CHAIN_ID.get(str(network_slug or ""))
    if "ramses" in dex:
        if _is_evm_address(address) and chain_id:
            return (f"https://www.ramses.xyz/liquidity/{address}"
                    f"?chainId={chain_id}")
        return None
    if ("aerodrome" in dex or "aero-slipstream" in dex
            or "velodrome" in dex):
        if _is_evm_address(address) and chain_id in AERO_CHAIN_IDS:
            return f"https://app.aero.xyz/deposit/{chain_id}-{address}"
        return DEX_POOLS_PAGES["aerodrome"]
    if dex.startswith("raydium"):
        return DEX_POOLS_PAGES["raydium"]
    if dex == "meteora" or dex.startswith("meteora-dlmm"):
        return DEX_POOLS_PAGES["meteora"]
    if dex.startswith("orca"):
        return DEX_POOLS_PAGES["orca"]
    if dex.startswith("camelot"):
        return DEX_POOLS_PAGES["camelot-v3"]
    return None


def is_dynamic_fee_dex(dex):
    """DEX de fee dinâmica (Ramses, Aero/Aerodrome/Velodrome
    Slipstream): a fee real oscila abaixo da tier estática que o
    GeckoTerminal classifica e pode haver split das fees com o
    protocolo/gauge e recompensas separadas. Nessas linhas, APR e
    fees calculados pelo painel são TETO teórico (exibidos com ≤),
    nunca estimativa — o split varia por pool, então nenhum
    percentual fixo é aplicado. Verificado em 2026-12-19 na
    PONS/WETH da Ramses: tier 1% no GeckoTerminal x fee de 0,18%
    na tela, fees reais de 24h de US$ 7,10 mil contra teto de
    US$ 35,7 mil, split 75% LP / 25% buybacks."""
    dex = str(dex or "").lower()
    return "ramses" in dex or "slipstream" in dex


def fmt_ceiling(formatted, row):
    """Prefixa ≤ em APR/fees de DEX de fee dinâmica (teto teórico)."""
    if (formatted in (None, "", "—")
            or not is_dynamic_fee_dex((row or {}).get("dex"))):
        return formatted
    return f"≤ {formatted}"


def degen_metrics(row, aporte_usd):
    """Anti-ilusão: o que o SEU aporte faria, já diluindo a pool.

    APR ajustado = fees24h x 365 / (TVL + aporte)
    fees/dia p/ você = fees24h x aporte / (TVL + aporte)
    Supõe fatia proporcional do TVL (full-range); faixa concentrada
    pode multiplicar a coleta enquanto estiver dentro do range, mas
    também sai dele. Não desconta IL nem queda do token. Em DEX de
    fee dinâmica (is_dynamic_fee_dex), o resultado é teto teórico:
    supõe a fee da tier e 100% das fees para o LP.
    """
    tvl = row.get("tvl_usd") or 0.0
    fees = row.get("fees_24h_usd")
    aporte = max(_f(aporte_usd, 0.0) or 0.0, 0.0)
    total = tvl + aporte
    if not total:
        return {"share_pct": None, "apr_ajustado_pct": None,
                "fees_day_aporte_usd": None}
    return {
        "share_pct": aporte / total * 100.0,
        "apr_ajustado_pct": (fees * 365.0 / total * 100.0)
        if fees is not None else None,
        "fees_day_aporte_usd": (fees * aporte / total)
        if fees is not None else None,
    }


def risk_tier(row):
    """Selo de risco grosseiro por TVL/APR/idade/queda de 24h."""
    tvl = row.get("tvl_usd") or 0.0
    apr = row.get("fee_apr_pct") or 0.0
    age = row.get("age_days")
    change = row.get("change_24h_pct")
    if (tvl < 10_000 or apr > 1000 or (age is not None and age < 1)
            or (change is not None and change < -50)):
        return "🔴 Extremo"
    if tvl < 50_000 or apr > 300 or (age is not None and age < 7):
        return "🟠 Alto"
    return "🟡 Moderado"


def fetch_geckoterminal(network_slug, source="trending_pools", pages=3):
    """Busca pools no GeckoTerminal (público, sem chave; ~30 req/min)."""
    import requests

    headers = {"Accept": "application/json",
               "User-Agent": "DeFiLiquidityManager/1.0"}
    rows, seen, last_error = [], set(), None
    for page in range(1, max(int(pages), 1) + 1):
        url = f"{GECKO_API_BASE}/networks/{network_slug}/{source}"
        try:
            resp = requests.get(url, params={"page": page},
                                headers=headers, timeout=20)
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code}"
                break
            page_rows = normalize_geckoterminal(resp.json(), network_slug)
        except Exception as exc:
            last_error = str(exc)
            break
        if not page_rows:
            break
        for row in page_rows:
            key = row["address"] or row["pool"]
            if key not in seen:
                seen.add(key)
                rows.append(row)
    if not rows and last_error:
        raise RuntimeError(
            f"Não foi possível consultar o GeckoTerminal ({last_error}).")
    return rows


def _cached_fetch_gecko(network_slug, source, pages):
    return fetch_geckoterminal(network_slug, source, pages)


if st is not None:
    _cached_fetch_gecko = st.cache_data(
        ttl=300, show_spinner=False)(_cached_fetch_gecko)


# ----------------------------------------------------------------------
# Pares Correlacionados (DefiLlama Yields)
# ----------------------------------------------------------------------
# Camada entre a base segura e o degen: dois tokens que representam
# quase o mesmo ativo (ETH/wstETH, SOL/JitoSOL, WBTC/cbBTC, ouro/ouro).
# IL quase zero e faixa apertada funciona, mas o APY de fees costuma ser
# baixo e o risco principal vira depeg/emissor, não o preço. LSTs
# (wstETH, JitoSOL...) ainda rendem staking por dentro, além das fees —
# esse rendimento NÃO entra no fees/dia calculado aqui.
# Filtro: ilRisk="no", stablecoin=false, exposure="multi", redes do
# usuário, TVL mínimo. Fora: mesmo token dos dois lados (AERO-AERO) e
# vaults de token único disfarçados (ex.: GMX WBTC.B-WBTC.B).

def _is_degenerate_pair(symbol):
    """True se os dois lados do par são o mesmo token (AERO-AERO)."""
    parts = [t.strip().upper() for t in str(symbol or "").split("-")
             if t.strip()]
    return len(parts) < 2 or len(set(parts)) < len(parts)


def defillama_source_link(pool_id):
    """Página da pool na DefiLlama Yields (fonte do dado)."""
    pool_id = str(pool_id or "")
    if re.fullmatch(r"[0-9a-fA-F-]{36}", pool_id):
        return f"https://defillama.com/yields/pool/{pool_id}"
    return None


def defillama_dex_link(project, chain, pool_meta, underlying_tokens):
    """Link p/ adicionar liquidez a partir dos dados da DefiLlama.

    A DefiLlama NÃO traz o endereço da pool, só os tokens. Então:
    - Uniswap v3: deep link de criar posição com os endereços dos
      dois tokens + fee tier (poolMeta, ex.: "0.01%") + rede. Tokens
      e fee identificam a pool existente sem depender do nome.
    - Demais protocolos: página de pools/busca da DEX (busque pelo
      endereço do token), ou None sem mapeamento confiável
      (ex.: Fluid, Balancer, Uniswap v4 com hook desconhecido).
    """
    project = str(project or "").lower()
    if project == "uniswap-v3":
        tokens = [str(t) for t in (underlying_tokens or [])
                  if _is_evm_address(t)]
        fee_pct = parse_fee_pct_from_name(pool_meta)
        chain_slug = {"Base": "base", "Arbitrum": "arbitrum",
                      "Polygon": "polygon", "Ethereum": "ethereum",
                      "Robinhood Chain": "robinhood"}.get(str(chain))
        tick_spacing = {100: 1, 500: 10, 3000: 60, 10000: 200}
        if len(tokens) >= 2 and fee_pct is not None and chain_slug:
            fee_amount = int(round(fee_pct * 10000))
            if fee_amount in tick_spacing:
                from urllib.parse import quote
                fee_json = quote(
                    '{"feeAmount":%d,"tickSpacing":%d,"isDynamic":false}'
                    % (fee_amount, tick_spacing[fee_amount]), safe="")
                return ("https://app.uniswap.org/positions/create"
                        f"?currencyA={tokens[0]}&currencyB={tokens[1]}"
                        f"&chain={chain_slug}&fee={fee_json}&step=1")
        return None
    return DEX_POOLS_PAGES.get(project)


def normalize_defillama_correlated(payload, chains=None, min_tvl=100_000.0):
    """Filtra/padroniza pools correlacionadas da DefiLlama Yields."""
    chains = list(chains) if chains else list(CORRELATED_CHAINS)
    pools = payload.get("data") if isinstance(payload, dict) else payload
    rows = []
    for pool in pools or []:
        if not isinstance(pool, dict):
            continue
        if pool.get("ilRisk") != "no" or pool.get("stablecoin"):
            continue
        if pool.get("exposure") != "multi":
            continue
        chain = str(pool.get("chain") or "")
        if chain not in chains:
            continue
        project = str(pool.get("project") or "")
        if project in CORRELATED_EXCLUDE_PROJECTS:
            continue
        symbol = str(pool.get("symbol") or "")
        if _is_degenerate_pair(symbol):
            continue
        tvl = _f(pool.get("tvlUsd"), None)
        if tvl is None or tvl < (min_tvl or 0):
            continue
        apy_base = _f(pool.get("apyBase"), None)
        apy_reward = _f(pool.get("apyReward"), None)
        rows.append({
            "pool": symbol.replace("-", "/"),
            "chain": chain,
            "project": project,
            "tvl_usd": tvl,
            "volume_1d_usd": _f(pool.get("volumeUsd1d"), None),
            "volume_7d_usd": _f(pool.get("volumeUsd7d"), None),
            "apy_base_pct": apy_base,
            "apy_reward_pct": apy_reward,
            "apy_total_pct": _f(pool.get("apy"), None),
            "apy_base_7d_pct": _f(pool.get("apyBase7d"), None),
            "outlier": bool(pool.get("outlier")),
            "reward_dominates": bool(
                apy_reward and apy_base is not None
                and apy_reward > max(apy_base, 0.0)),
            "pool_id": str(pool.get("pool") or ""),
            "fee_tier": str(pool.get("poolMeta") or ""),
            "underlying_tokens": [str(t) for t in
                                  (pool.get("underlyingTokens") or [])
                                  if t],
            "token_contract": next(
                (str(t) for t in (pool.get("underlyingTokens") or [])
                 if t), ""),
            "dex_link": defillama_dex_link(
                project, chain, pool.get("poolMeta"),
                pool.get("underlyingTokens")),
            "source_link": defillama_source_link(pool.get("pool")),
        })
    return rows


def correlated_metrics(row, aporte_brl, usd_brl=DEFAULT_USD_BRL):
    """Fees/dia estimadas p/ o aporte (só APY base, sem incentivo).

    fees/dia (R$) = aporte × apyBase/100/365. É foto anualizada: supõe
    manter o ritmo e ficar dentro da faixa; não inclui staking embutido
    de LST, IL residual, depeg nem custos de entrada/saída.
    """
    aporte = max(_f(aporte_brl, 0.0) or 0.0, 0.0)
    rate = _f(usd_brl, DEFAULT_USD_BRL) or DEFAULT_USD_BRL
    aporte_usd = aporte / rate if rate else 0.0
    tvl = row.get("tvl_usd") or 0.0
    apy_base = row.get("apy_base_pct")
    fees_day_brl = (aporte * apy_base / 100.0 / 365.0
                    if apy_base is not None else None)
    return {
        "fees_day_brl": fees_day_brl,
        "share_pct": (aporte_usd / (tvl + aporte_usd) * 100.0
                      if tvl + aporte_usd else None),
        "capital_for_1_brl_day": (36500.0 / apy_base
                                  if apy_base and apy_base > 0 else None),
    }


def _fetch_defillama_payload():
    """Resposta bruta da DefiLlama Yields (público, sem chave).

    Base e Pares Correlacionados leem a mesma resposta: um download
    só por janela de cache, cada seção com seu filtro.
    """
    import requests

    headers = {"Accept": "application/json",
               "User-Agent": "DeFiLiquidityManager/1.0"}
    try:
        resp = requests.get(DEFILLAMA_YIELDS_URL, headers=headers,
                            timeout=30)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        return resp.json()
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"Não foi possível consultar a DefiLlama ({exc}).") from exc


def _cached_defillama_payload():
    return _fetch_defillama_payload()


if st is not None:
    _cached_defillama_payload = st.cache_data(
        ttl=600, show_spinner=False)(_cached_defillama_payload)


def fetch_defillama_correlated(chains=None, min_tvl=100_000.0):
    """Busca pares correlacionados na DefiLlama Yields (público, sem chave)."""
    return normalize_defillama_correlated(
        _fetch_defillama_payload(), chains, min_tvl)


def _cached_fetch_defillama(chains_key, min_tvl):
    chains = list(chains_key) if chains_key else None
    return normalize_defillama_correlated(
        _cached_defillama_payload(), chains, min_tvl)


if st is not None:
    _cached_fetch_defillama = st.cache_data(
        ttl=600, show_spinner=False)(_cached_fetch_defillama)



# ----------------------------------------------------------------------
# Tokens de Ações (ações/ETFs tokenizados via GeckoTerminal)
# ----------------------------------------------------------------------
# Busca pública sem chave em /search/pools?query={ticker}&network=...
# (verificado ao vivo em 2026-12-16 nas duas redes). A busca por
# ticker traz cópias, então o filtro é rígido: um lado do par é
# exatamente o ticker da lista branca (puro na Robinhood, com "x"
# na Solana), o outro lado é cripto/stable conhecida, e só ficam
# as pools do contrato de ação com maior liquidez somada nos
# resultados. Isso reduz cópia, mas NÃO prova que é o token
# oficial — conferir emissor/contrato continua obrigatório.
# Fee tier só existe quando aparece no nome da pool (comum na
# Robinhood/Uniswap; na Solana/Raydium o nome não traz a taxa,
# então APR/fees ficam desconhecidos, nunca inventados). A API
# gratuita limita ~30 req/min: busca só os tickers selecionados,
# com cache de 10 min, e devolve resultado parcial avisando quais
# tickers falharam (ex.: HTTP 429) em vez de quebrar a aba.

def stock_token_symbol(ticker, network_slug):
    """Símbolo do token na rede: SPY (Robinhood) / SPYx (Solana)."""
    ticker = str(ticker or "").upper()
    return ticker + "x" if network_slug == "solana" else ticker


def _pair_parts(name):
    """['MSTR', 'USDG'] de 'MSTR / USDG 0.25%' (sem o fee tier)."""
    clean = re.sub(r"\s*\d+(?:\.\d+)?%\s*$", "", str(name or ""))
    return [part.strip() for part in clean.split("/") if part.strip()]


def normalize_stock_pools(payload, network_slug, ticker):
    """Filtra a busca do GeckoTerminal p/ pools do ticker da lista.

    Retorna só pools ticker x cripto/stable conhecida, do contrato
    de ação dominante (maior liquidez somada) — cópia com o mesmo
    nome e pool vazia fica fora.
    """
    ticker = str(ticker or "").upper()
    if ticker not in STOCK_TOKENS:
        return []
    symbol = stock_token_symbol(ticker, network_slug)
    name_label, tier = STOCK_TOKENS[ticker]
    network_label = next(
        (label for label, slug in STOCK_NETWORKS.items()
         if slug == network_slug), network_slug)
    candidates = []
    for row in normalize_geckoterminal(payload, network_slug):
        parts = _pair_parts(row.get("pool"))
        if len(parts) != 2 or symbol not in parts:
            continue
        other = parts[1] if parts[0] == symbol else parts[0]
        if other not in STOCK_QUOTE_SYMBOLS:
            continue
        stock_token = (row.get("base_token") if parts[0] == symbol
                       else row.get("quote_token")) or ""
        if not stock_token:
            continue
        candidates.append({**row, "ticker": ticker,
                           "stock_name": name_label,
                           "token_symbol": symbol,
                           "stock_token": stock_token,
                           "risco_acao": tier,
                           "network_label": network_label})
    if not candidates:
        return []
    liquidity_by_token = {}
    for row in candidates:
        liquidity_by_token[row["stock_token"]] = (
            liquidity_by_token.get(row["stock_token"], 0.0)
            + (row.get("tvl_usd") or 0.0))
    dominant = max(liquidity_by_token, key=liquidity_by_token.get)
    return [row for row in candidates
            if row["stock_token"] == dominant]


def stock_metrics(row, aporte_brl, usd_brl=DEFAULT_USD_BRL):
    """Fees/dia p/ o aporte em R$, com diluição (mesma conta do
    Radar Degen: fees24h × aporte ÷ (TVL + aporte))."""
    rate = _f(usd_brl, DEFAULT_USD_BRL) or DEFAULT_USD_BRL
    aporte_usd = (max(_f(aporte_brl, 0.0) or 0.0, 0.0) / rate
                  if rate else 0.0)
    metrics = degen_metrics(row, aporte_usd)
    fees_usd = metrics.get("fees_day_aporte_usd")
    metrics["fees_day_brl"] = (fees_usd * rate
                               if fees_usd is not None else None)
    return metrics


def fetch_stock_tokens(network_slug, tickers):
    """Busca pools dos tickers selecionados. Retorna (linhas,
    tickers_que_falharam) — parcial com aviso, nunca exceção por
    um ticker só; exceção só se nada foi obtido e houve erro."""
    import time

    import requests

    headers = {"Accept": "application/json",
               "User-Agent": "DeFiLiquidityManager/1.0"}
    rows, failed, seen = [], [], set()
    wanted = [t for t in (tickers or []) if t in STOCK_TOKENS]
    for i, ticker in enumerate(wanted):
        if i:
            time.sleep(0.35)  # respeita o limite da API gratuita
        query = stock_token_symbol(ticker, network_slug)
        try:
            resp = requests.get(
                f"{GECKO_API_BASE}/search/pools",
                params={"query": query, "network": network_slug,
                        "page": 1},
                headers=headers, timeout=20)
            if resp.status_code != 200:
                failed.append(f"{ticker} (HTTP {resp.status_code})")
                if resp.status_code == 429:
                    failed.extend(
                        f"{t} (não consultado: limite da API)"
                        for t in wanted[i + 1:])
                    break
                continue
            found = normalize_stock_pools(resp.json(), network_slug,
                                          ticker)
        except Exception as exc:
            failed.append(f"{ticker} ({exc})")
            continue
        for row in found:
            key = row["address"] or row["pool"]
            if key not in seen:
                seen.add(key)
                rows.append(row)
    if not rows and failed and len(failed) >= len(wanted):
        raise RuntimeError(
            "Não foi possível consultar o GeckoTerminal para os "
            "tokens de ações (" + "; ".join(failed[:3]) + ").")
    return rows, failed


def _cached_fetch_stocks(network_slug, tickers_key):
    return fetch_stock_tokens(network_slug, list(tickers_key))


if st is not None:
    _cached_fetch_stocks = st.cache_data(
        ttl=600, show_spinner=False)(_cached_fetch_stocks)


# ----------------------------------------------------------------------
# Formatação
# ----------------------------------------------------------------------

def fmt_usd(value):
    if value is None:
        return "—"
    sign = "-" if value < 0 else ""
    return f"{sign}US$ {abs(value):,.2f}"


def fmt_brl(value):
    if value is None:
        return "—"
    sign = "-" if value < 0 else ""
    return f"{sign}R$ {abs(value):,.2f}"


def fmt_pct(value, digits=1):
    if value is None:
        return "—"
    return f"{value:.{digits}f}%"


def fmt_big_pct(value):
    """Percentual com separador de milhar (APR degen passa de 10.000%)."""
    if value is None:
        return "—"
    return f"{value:,.0f}%" if abs(value) >= 100 else f"{value:,.1f}%"


def fmt_age(days):
    if days is None:
        return "—"
    if days < 1:
        return f"{days * 24:.0f}h"
    if days < 90:
        return f"{days:.0f}d"
    return f"{days / 30.44:.0f} meses"


def position_label(pos):
    return (f"{pos.get('protocol') or '—'} · {pos.get('pool') or '—'} "
            f"({pos.get('network') or '—'}) · #{str(pos.get('id'))[:8]}")


# ----------------------------------------------------------------------
# Interface Streamlit
# ----------------------------------------------------------------------

def _check_password():
    """Senha via secret DASHBOARD_PASSWORD (st.secrets ou ambiente)."""
    expected = get_secret("DASHBOARD_PASSWORD")
    if not expected:
        st.warning("⚠️ Painel sem senha. Qualquer pessoa com o link pode "
                   "abrir. Defina o secret DASHBOARD_PASSWORD (no Streamlit "
                   "Cloud: Settings > Secrets) para proteger.")
        return True
    if st.session_state.get("authenticated"):
        return True
    # "Manter conectado": token derivado da senha guardado no endereço
    # (query param), para atualizar a página não pedir senha de novo.
    # Quem tiver o endereço completo com o token entra sem senha — não
    # compartilhe esse link; trocar a senha invalida o token.
    token = hashlib.sha256(("painel:" + expected).encode()).hexdigest()[:32]
    try:
        if hmac.compare_digest(str(st.query_params.get("auth", "")), token):
            st.session_state["authenticated"] = True
            return True
    except Exception:
        pass
    st.title("🔒 DeFi Liquidity Manager")
    typed = st.text_input("Senha do painel", type="password")
    remember = st.checkbox("Manter conectado neste aparelho", value=True)
    if st.button("Entrar"):
        if hmac.compare_digest(
                hashlib.sha256(typed.encode()).hexdigest(),
                hashlib.sha256(expected.encode()).hexdigest()):
            st.session_state["authenticated"] = True
            if remember:
                try:
                    st.query_params["auth"] = token
                except Exception:
                    pass
            st.rerun()
        else:
            st.error("Senha incorreta.")
    return False


def _position_form_fields(prefix, pos=None):
    pos = pos or {}
    c1, c2, c3 = st.columns(3)
    network = c1.selectbox(
        "Rede", NETWORKS,
        index=NETWORKS.index(pos["network"]) if pos.get("network") in NETWORKS else 0,
        key=f"{prefix}_network")
    protocol = c2.text_input("Protocolo (ex.: Uniswap V3, Raydium)",
                             value=pos.get("protocol", ""), key=f"{prefix}_protocol")
    pool = c3.text_input("Par (ex.: WETH/USDT0)", value=pos.get("pool", ""),
                         key=f"{prefix}_pool")
    c1, c2, c3 = st.columns(3)
    ptype = c1.selectbox("Tipo", ["CLMM", "AMM"],
                         index=0 if pos.get("type", "CLMM") == "CLMM" else 1,
                         key=f"{prefix}_type")
    fee_tier = c2.number_input("Fee tier (%)", min_value=0.0, step=0.01,
                               value=float(pos.get("fee_tier") or 0.0),
                               key=f"{prefix}_fee_tier")
    opened = c3.date_input("Data de abertura",
                           value=parse_date(pos.get("opened_at")) or date.today(),
                           key=f"{prefix}_opened")
    c1, c2, c3 = st.columns(3)
    capital = c1.number_input("Capital investido (US$)", min_value=0.0, step=10.0,
                              value=float(pos.get("capital_invested") or 0.0),
                              key=f"{prefix}_capital")
    current_value = c2.number_input("Valor atual do principal (US$)", min_value=0.0,
                                    step=1.0, value=float(pos.get("current_value") or 0.0),
                                    key=f"{prefix}_value")
    active = c3.checkbox("Posição ativa", value=bool(pos.get("active", True)),
                         key=f"{prefix}_active")
    c1, c2 = st.columns(2)
    current_apr = c1.number_input(
        "APR atual da posição (%)", min_value=0.0, step=0.1,
        value=float(pos.get("current_apr_pct") or 0.0),
        key=f"{prefix}_current_apr",
        help="APR que a DEX mostra hoje para esta posição (ex.: 30,79). "
             "É dele que sai a estimativa de fees/dia da aba Meta & "
             "Coletas; atualize quando conferir a posição. Varia com "
             "volume e liquidez — não é garantia.")
    c2.caption("Fees/dia estimadas desta posição: "
               + (fmt_usd(current_value * current_apr / 100.0 / 365.0)
                  if current_apr > 0 else "— (informe o APR atual)")
               + "/dia pelo APR atual.")
    c1, c2, c3 = st.columns(3)
    fees_acc = c1.number_input("Fees acumuladas na pool (US$)", min_value=0.0, step=0.1,
                               value=float(pos.get("fees_accumulated") or 0.0),
                               key=f"{prefix}_fees_acc")
    fees_col = c2.number_input("Fees já coletadas (US$)", min_value=0.0, step=0.1,
                               value=float(pos.get("fees_collected") or 0.0),
                               key=f"{prefix}_fees_col")
    outside = c3.number_input(
        "Saldo fora da pool (US$)", min_value=0.0, step=0.1,
        value=float(pos.get("outside_balance_usd") or 0.0),
        key=f"{prefix}_outside",
        help="Troco/reserva na carteira que veio do capital investido "
             "(ex.: os US$ 2,60 fora da SOL/USDC). Entra no patrimônio "
             "e no PnL; não é fees.")
    c1, c2, c3 = st.columns(3)
    range_min = c1.number_input("Faixa mínima (preço)", min_value=0.0, step=1.0,
                                value=float(pos.get("range_min") or 0.0),
                                key=f"{prefix}_range_min")
    range_max = c2.number_input("Faixa máxima (preço)", min_value=0.0, step=1.0,
                                value=float(pos.get("range_max") or 0.0),
                                key=f"{prefix}_range_max")
    current_price = c3.number_input("Preço atual", min_value=0.0, step=1.0,
                                    value=float(pos.get("current_price") or 0.0),
                                    key=f"{prefix}_price")
    in_manual = st.checkbox("Dentro da faixa (manual, se não informar preços)",
                            value=bool(pos.get("in_range_manual", False)),
                            key=f"{prefix}_in_manual")
    wallet = st.text_input("Endereço público da carteira (opcional, só leitura)",
                           value=pos.get("wallet_address", ""), key=f"{prefix}_wallet")
    notes = st.text_area("Observações", value=pos.get("notes", ""), key=f"{prefix}_notes")
    return {
        "network": network, "protocol": protocol.strip(), "pool": pool.strip(),
        "type": ptype, "fee_tier": fee_tier or None,
        "current_apr_pct": current_apr,
        "opened_at": opened.isoformat(), "capital_invested": capital,
        "current_value": current_value, "active": active,
        "fees_accumulated": fees_acc, "fees_collected": fees_col,
        "outside_balance_usd": outside,
        "range_min": range_min or None, "range_max": range_max or None,
        "current_price": current_price or None, "in_range_manual": in_manual,
        "wallet_address": wallet.strip(), "notes": notes.strip(),
    }


def _fmt_goal_milestone(value):
    if value >= 1000 and float(value).is_integer() and value % 1000 == 0:
        return f"R$ {value / 1000:.0f} mil"
    return fmt_brl(value)


def _render_strategy_header_card(data):
    # Card do ciclo 4+1 ao lado do card dos R$ 100 mil, acima das
    # abas. Mostra onde o ciclo está, quanto falta para a próxima
    # manobra e qual é essa manobra. Atualiza com as posições e os
    # ajustes salvos na aba Meta & Coletas.
    s = strategy_cycle_summary(data)
    pct = s["progress_pct"]
    bar_width = min(max(pct, 1.5 if pct > 0 else 0.0), 100.0)
    if s["fifth"]:
        big_value = fmt_usd(s["fifth_value_usd"])
        big_sub = (f"de {fmt_usd(s['target_usd'])} · faltam "
                   f"<b style='color:#ffffff'>{fmt_usd(s['missing_usd'])}</b>")
        fifth_label = f"🔥 Quinta atual · {s['fifth_name']}"
    else:
        big_value = fmt_usd(s["seed_accumulated_usd"])
        big_sub = (f"de {fmt_usd(s['seed_target_usd'])} de semente · faltam "
                   f"<b style='color:#ffffff'>{fmt_usd(s['missing_usd'])}</b>")
        fifth_label = "🌱 Nova quinta · ainda zerada"
    main_chips = []
    for index in range(s["main_target_count"]):
        if index < len(s["mains"]):
            position = s["mains"][index]
            label = str(position.get("pair") or f"Principal {index + 1}")
            icon, color = "●", "#3ddc84"
            value = fmt_usd(position_patrimony(position))
        else:
            label = f"Principal {index + 1}"
            icon, color = "○", "#8b919e"
            value = "a criar"
        main_chips.append(
            f"<span style='color:{color};white-space:nowrap'>"
            f"{icon} {label} · {value}</span>")
    mini_box = ("background:rgba(255,255,255,0.05);"
                "border:1px solid rgba(255,255,255,0.10);"
                "border-radius:10px;padding:8px 10px")
    mini_label = ("font-size:0.72rem;letter-spacing:0.04em;"
                  "text-transform:uppercase;color:#aeb4c0")
    mini_value = "font-size:1.02rem;font-weight:700;color:#ffffff"
    mini_sub = "font-size:0.78rem;color:#c9ccd4"
    st.markdown(f"""
    <div style='background:linear-gradient(135deg,#1d1a2e,#1e2129 55%,#262a33);
                border:1px solid #6d5bd0;border-radius:16px;
                padding:16px 18px 14px;height:100%;
                box-shadow:0 8px 24px rgba(0,0,0,0.35);color:#fafafa'>
      <div style='display:flex;justify-content:space-between;
                  align-items:flex-start;gap:12px;flex-wrap:wrap'>
        <div>
          <div style='font-size:1.18rem;font-weight:800;line-height:1.2'>
            🔄 Ciclo 4+1 · {s["stage"]}</div>
          <div style='font-size:0.85rem;color:#c9ccd4;margin-top:2px'>
            {fifth_label}</div>
        </div>
        <div style='background:#e7e2ff;color:#35246e;font-weight:800;
                    border-radius:999px;padding:4px 12px;
                    font-size:0.95rem;white-space:nowrap'>
          {s["main_count"]} de {s["main_target_count"]} principais</div>
      </div>
      <div style='display:flex;justify-content:space-between;
                  align-items:baseline;gap:12px;flex-wrap:wrap;
                  margin-top:10px'>
        <div style='font-size:1.9rem;font-weight:800;line-height:1.1'>
          {big_value}</div>
        <div style='font-size:0.9rem;color:#c9ccd4;text-align:right'>
          {big_sub}<br>{fmt_pct(pct, 1)} da próxima manobra</div>
      </div>
      <div title='{fmt_pct(pct, 1)} da próxima manobra'
           style='height:10px;background:#10131a;border-radius:999px;
                  border:1px solid rgba(255,255,255,0.12);
                  margin-top:10px;overflow:hidden'>
        <div style='height:100%;width:{bar_width:.2f}%;
                    background:linear-gradient(90deg,#8b7cf6,#ffd166);
                    border-radius:999px'></div>
      </div>
      <div style='display:flex;gap:10px;flex-wrap:wrap;
                  font-size:0.78rem;margin-top:8px'>
        {"".join(main_chips)}
      </div>
      <div style='display:grid;
                  grid-template-columns:repeat(auto-fit,minmax(140px,1fr));
                  gap:8px;margin-top:12px'>
        <div style='{mini_box}'>
          <div style='{mini_label}'>🧱 Base principal</div>
          <div style='{mini_value}'>{fmt_usd(s["main_total_usd"])}</div>
          <div style='{mini_sub}'>{s["main_count"]} pool(s) trabalhando</div>
        </div>
        <div style='{mini_box}'>
          <div style='{mini_label}'>💪 Acumulado p/ aporte</div>
          <div style='{mini_value}'>{fmt_brl(s["accumulated_new_brl"])}</div>
          <div style='{mini_sub}'>atualizar na aba Meta &amp; Coletas</div>
        </div>
        <div style='{mini_box}'>
          <div style='{mini_label}'>🌱 Semente da próxima quinta</div>
          <div style='{mini_value}'>{fmt_usd(s["seed_target_usd"])}</div>
          <div style='{mini_sub}'>só com taxas das principais</div>
        </div>
      </div>
      <div style='margin-top:12px;font-size:0.92rem;font-weight:700;
                  color:#ffd166'>Próxima manobra: {s["next_move"]}</div>
      <div style='margin-top:4px;font-size:0.76rem;color:#aeb4c0'>
        A quinta fecha por inteiro e volta a zero; a nova nasce dos
        rendimentos da base. Atualiza com as posições registradas.</div>
    </div>
    """, unsafe_allow_html=True)


def _render_goal_header_card(data):
    # Card de incentivo no canto superior direito, acima das abas:
    # por ficar fora das abas, continua visível em qualquer uma
    # delas. Atualiza sozinho com patrimônio, câmbio e os ajustes
    # da projeção (aba Meta & Coletas). Cenários ilustrativos.
    s = goal_card_summary(data)
    current, goal, pct = s["current_brl"], s["goal_brl"], s["pct_goal"]
    trad, pools, good = s["scenarios"]
    bar_pct = min(max(pct, 0.0), 100.0)
    # Largura mínima só para o preenchimento ser visível no começo;
    # o percentual escrito ao lado é sempre o exato.
    bar_width = max(bar_pct, 1.5) if current > 0 else 0.0
    next_milestone = s["next_milestone_brl"]
    if next_milestone:
        next_value = fmt_brl(next_milestone)
        next_sub = f"faltam {fmt_brl(next_milestone - current)}"
    else:
        next_value, next_sub = "🏁 Meta atingida", "hora da próxima meta"
    if pct >= 100:
        incentive = "Meta atingida. Agora é proteger, coletar e mirar a próxima."
    elif pct < 1:
        incentive = ("O primeiro 1% é o mais lento — é aqui que a "
                     "constância vence.")
    else:
        incentive = ("Cada aporte e cada taxa reinvestida empurram a "
                     "estrela para a direita.")
    milestone_chips = []
    for mark in s["milestones"]:
        if mark <= current:
            icon, color = "●", "#3ddc84"
        elif mark == next_milestone:
            icon, color = "◉", "#ffd166"
        else:
            icon, color = "○", "#8b919e"
        milestone_chips.append(
            f"<span style='color:{color};white-space:nowrap'>"
            f"{icon} {_fmt_goal_milestone(mark)}</span>")
    mini_box = ("background:rgba(255,255,255,0.05);"
                "border:1px solid rgba(255,255,255,0.10);"
                "border-radius:10px;padding:8px 10px")
    mini_label = ("font-size:0.72rem;letter-spacing:0.04em;"
                  "text-transform:uppercase;color:#aeb4c0")
    mini_value = "font-size:1.02rem;font-weight:700;color:#ffffff"
    mini_sub = "font-size:0.78rem;color:#c9ccd4"
    st.markdown(f"""
    <div style='background:linear-gradient(135deg,#14261d,#1e2129 55%,#262a33);
                border:1px solid #2f6f4e;border-radius:16px;
                padding:16px 18px 14px;
                box-shadow:0 8px 24px rgba(0,0,0,0.35);color:#fafafa'>
      <div style='display:flex;justify-content:space-between;
                  align-items:flex-start;gap:12px;flex-wrap:wrap'>
        <div>
          <div style='font-size:1.18rem;font-weight:800;line-height:1.2'>
            🏁 Caminho para os {fmt_brl(goal)}</div>
          <div style='font-size:0.85rem;color:#c9ccd4;margin-top:2px'>
            ⭐ Você está aqui · patrimônio nas pools</div>
        </div>
        <div style='background:#d7f0e0;color:#0a5c2e;font-weight:800;
                    border-radius:999px;padding:4px 12px;
                    font-size:0.95rem;white-space:nowrap'>
          {fmt_pct(pct, 2)} da meta</div>
      </div>
      <div style='display:flex;justify-content:space-between;
                  align-items:baseline;gap:12px;flex-wrap:wrap;
                  margin-top:10px'>
        <div style='font-size:1.9rem;font-weight:800;line-height:1.1'>
          {fmt_brl(current)}</div>
        <div style='font-size:0.9rem;color:#c9ccd4;text-align:right'>
          faltam <b style='color:#ffffff'>{fmt_brl(s["missing_brl"])}</b><br>
          {fmt_usd(s["patrimony_usd"])} × câmbio {s["usd_brl"]:.2f}</div>
      </div>
      <div title='{fmt_pct(pct, 2)} da meta'
           style='height:10px;background:#10131a;border-radius:999px;
                  border:1px solid rgba(255,255,255,0.12);
                  margin-top:10px;overflow:hidden'>
        <div style='height:100%;width:{bar_width:.2f}%;
                    background:linear-gradient(90deg,#2fbf71,#ffd166);
                    border-radius:999px'></div>
      </div>
      <div style='display:flex;gap:10px;flex-wrap:wrap;
                  font-size:0.78rem;margin-top:8px'>
        {"".join(milestone_chips)}
      </div>
      <div style='display:grid;
                  grid-template-columns:repeat(auto-fit,minmax(140px,1fr));
                  gap:8px;margin-top:12px'>
        <div style='{mini_box}'>
          <div style='{mini_label}'>🎯 Próxima marca</div>
          <div style='{mini_value}'>{next_value}</div>
          <div style='{mini_sub}'>{next_sub}</div>
        </div>
        <div style='{mini_box}'>
          <div style='{mini_label}'>💪 Aporte do plano</div>
          <div style='{mini_value}'>{fmt_brl(s["monthly_brl"])}/mês</div>
          <div style='{mini_sub}'>+ reinvestir as taxas coletadas</div>
        </div>
        <div style='{mini_box}'>
          <div style='{mini_label}'>⏳ Prazo estimado</div>
          <div style='{mini_value}'>
            Pools {pools["rate_pct"]:.0f}%: {format_months_pt(pools["months"])}</div>
          <div style='{mini_sub}'>
            anos bons {good["rate_pct"]:.0f}%: {format_months_pt(good["months"])}</div>
        </div>
      </div>
      <div style='margin-top:12px;font-size:0.92rem;font-weight:700;
                  color:#ffd166'>{incentive}</div>
      <div style='margin-top:4px;font-size:0.76rem;color:#aeb4c0'>
        Tradicional {trad["rate_pct"]:.0f}%: {format_months_pt(trad["months"])}
        a partir de hoje · cenário ilustrativo, sem garantia ·
        atualiza com patrimônio, câmbio e ajustes da projeção.</div>
    </div>
    """, unsafe_allow_html=True)


def _projection_section(data, total_patrimony_usd, usd_brl):
    """Projeção 'Caminho para os R$ 100 mil' na aba Meta & Coletas.

    Duas bases, rotuladas: (1) cenário de referência editável
    (padrão R$ 1.000 + R$ 300/mês) com as curvas dos três cenários;
    (2) a partir do patrimônio atual nas pools, convertido pelo
    câmbio do painel. Cenários ilustrativos, sem garantia.
    """
    cfg = projection_config(data)
    initial = cfg["projection_initial_brl"]
    monthly = cfg["projection_monthly_brl"]
    goal = cfg["projection_goal_brl"]
    scenarios = [
        ("Tradicional bom", cfg["projection_rate_traditional_pct"]),
        ("Pools pé no chão (líquido)", cfg["projection_rate_pools_pct"]),
        ("Pools anos bons (líquido)",
         cfg["projection_rate_pools_good_pct"]),
    ]
    current_brl = max(_f(total_patrimony_usd), 0.0) * usd_brl
    pct_goal = current_brl / goal * 100.0 if goal > 0 else 0.0
    missing = max(goal - current_brl, 0.0)

    st.subheader(f"🏁 Caminho para os {fmt_brl(goal)}")
    c1, c2, c3 = st.columns(3)
    c1.metric("⭐ Você está aqui (patrimônio nas pools)",
              fmt_brl(current_brl),
              delta=f"{fmt_usd(total_patrimony_usd)} × câmbio {usd_brl:.2f}")
    c2.metric("Percentual da meta", fmt_pct(pct_goal, 2),
              delta=f"em {date.today().strftime('%d/%m/%Y')}")
    c3.metric("Faltam para a meta", fmt_brl(missing))
    st.progress(min(pct_goal / 100.0, 1.0),
                text=f"{fmt_brl(current_brl)} de {fmt_brl(goal)} "
                     f"({fmt_pct(pct_goal, 2)})")

    months_base = [projection_months_to_goal(initial, monthly, rate, goal)
                   for _, rate in scenarios]
    months_current = [projection_months_to_goal(current_brl, monthly,
                                                rate, goal)
                      for _, rate in scenarios]
    horizon = max([m for m in months_base if m] + [12])
    horizon = min(horizon, 360)
    if pd is not None and alt is not None:
        # Escala logarítmica: sem ela, patrimônio de ~R$ 1 mil some
        # colado no zero num gráfico que vai até R$ 100 mil e só a
        # curva mais forte parece subir. No log, cada degrau vertical
        # é "dobrar o valor" e as três curvas + a estrela aparecem.
        rows_chart = []
        for (label, rate), months in zip(scenarios, months_base):
            name = f"{label} · {rate:.0f}% a.a."
            if months:
                name += f" → meta em {format_months_pt(months)}"
            curve = projection_curve(initial, monthly, rate, horizon)
            for m, v in enumerate(curve):
                if v > 0:
                    rows_chart.append({"Anos": m / 12.0, "Valor": v,
                                       "Cenário": name})
        df_chart = pd.DataFrame(rows_chart)
        lines = alt.Chart(df_chart).mark_line(strokeWidth=2.5).encode(
            x=alt.X("Anos:Q", title="Anos a partir de hoje"),
            y=alt.Y("Valor:Q", title="Patrimônio (R$, escala log)",
                    scale=alt.Scale(type="log",
                                    domain=[max(min(initial, current_brl)
                                                * 0.7, 100.0),
                                            goal * 1.3]),
                    axis=alt.Axis(format=",.0f")),
            color=alt.Color("Cenário:N", title="Cenário",
                            legend=alt.Legend(orient="bottom")),
            tooltip=[alt.Tooltip("Cenário:N"),
                     alt.Tooltip("Anos:Q", format=".1f"),
                     alt.Tooltip("Valor:Q", format=",.0f",
                                 title="R$")])
        goal_line = alt.Chart(pd.DataFrame(
            {"Valor": [goal]})).mark_rule(
                color="#8b919e", strokeDash=[6, 4]).encode(y="Valor:Q")
        star = alt.Chart(pd.DataFrame([{
            "Anos": 0.0, "Valor": max(current_brl, 1.0),
            "rotulo": f"⭐ Você está aqui: {fmt_brl(current_brl)} "
                      f"({fmt_pct(pct_goal, 2)} da meta)"}])
            ).mark_point(shape="star", size=420, filled=True,
                         color="#ffd166",
                         stroke="#7a5b00").encode(
            x="Anos:Q", y="Valor:Q",
            tooltip=[alt.Tooltip("rotulo:N", title="Hoje")])
        star_label = alt.Chart(pd.DataFrame([{
            "Anos": 0.0, "Valor": max(current_brl, 1.0),
            "rotulo": f"⭐ {fmt_brl(current_brl)}"}])
            ).mark_text(align="left", dx=10, dy=-4, fontSize=13,
                        fontWeight="bold", color="#ffd166").encode(
            x="Anos:Q", y="Valor:Q", text="rotulo:N")
        st.altair_chart((lines + goal_line + star + star_label).properties(
            height=380), use_container_width=True)
        st.caption("Eixo vertical em R$ em escala logarítmica (cada "
                   "degrau = dobrar o valor): é o que deixa a estrela "
                   "⭐ do seu patrimônio atual e as três curvas visíveis "
                   "ao mesmo tempo. Linha tracejada = meta. Curvas do "
                   f"cenário de referência: {fmt_brl(initial)} iniciais + "
                   f"{fmt_brl(monthly)}/mês, reinvestindo tudo.")
        # Zoom linear nos primeiros anos, onde ele está agora.
        zoom_months = min(horizon, 36)
        df_zoom = df_chart[df_chart["Anos"] <= zoom_months / 12.0]
        zoom = alt.Chart(df_zoom).mark_line(strokeWidth=2.5).encode(
            x=alt.X("Anos:Q", title="Anos a partir de hoje"),
            y=alt.Y("Valor:Q", title="Patrimônio (R$)",
                    axis=alt.Axis(format=",.0f")),
            color=alt.Color("Cenário:N", legend=None),
            tooltip=[alt.Tooltip("Cenário:N"),
                     alt.Tooltip("Anos:Q", format=".1f"),
                     alt.Tooltip("Valor:Q", format=",.0f", title="R$")])
        st.markdown("**🔍 Zoom: primeiros 3 anos** (escala normal)")
        st.altair_chart((zoom + star + star_label).properties(height=260),
                        use_container_width=True)
        st.caption("No zoom dá para ver a estrela ⭐ de hoje e como cada "
                   "cenário sai do lugar nos primeiros anos — é a parte "
                   "do caminho que você está vivendo agora.")
    elif pd is not None:
        chart = {"Anos": [m / 12.0 for m in range(horizon + 1)]}
        for (label, rate), months in zip(scenarios, months_base):
            name = f"{label} · {rate:.0f}% a.a."
            if months:
                name += f" → meta em {format_months_pt(months)}"
            chart[name] = [v / 1000.0 for v in
                           projection_curve(initial, monthly, rate, horizon)]
        chart["Meta"] = [goal / 1000.0] * (horizon + 1)
        chart["⭐ Você está aqui"] = [current_brl / 1000.0] + [None] * horizon
        st.line_chart(pd.DataFrame(chart).set_index("Anos"))
        st.caption("Eixo vertical em mil R$. A estrela no canto inferior "
                   "esquerdo é o seu patrimônio atual nas pools.")

    rows = []
    for (label, rate), m_base, m_cur in zip(scenarios, months_base,
                                            months_current):
        rows.append({
            "Cenário": label,
            "Taxa (a.a.)": f"{rate:.0f}%",
            f"Prazo no cenário de referência "
            f"({fmt_brl(initial)} + {fmt_brl(monthly)}/mês)":
                format_months_pt(m_base),
            "Prazo a partir do seu patrimônio atual "
            f"({fmt_brl(current_brl)} + {fmt_brl(monthly)}/mês)":
                format_months_pt(m_cur),
            "Total aportado do bolso (referência)":
                fmt_brl(initial + monthly * m_base) if m_base else "—",
        })
    if pd is not None:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    else:
        st.table(rows)
    st.caption("⚠️ Cenários ilustrativos, sem garantia de rendimento. As "
               "taxas das pools são líquidas estimadas — já descontando, "
               "na hipótese, perdas (impermanent loss e queda de token), "
               "tempo fora da faixa sem coletar, gas e swaps — e variam "
               "muito de ano para ano; anos ruins alongam o prazo. O "
               "tradicional também é hipótese (ex.: ~100% do CDI), antes "
               "de imposto e inflação. A maior alavanca sob seu controle "
               "é o aporte mensal: aumentar o aporte encurta o prazo sem "
               "aumentar o risco.")

    with st.expander("⚙️ Ajustar projeção (valor inicial, aporte, meta e taxas)"):
        with st.form("projection_form"):
            c1, c2, c3 = st.columns(3)
            new_initial = c1.number_input(
                "Valor inicial do cenário (R$)", min_value=0.0, step=100.0,
                value=float(initial))
            new_monthly = c2.number_input(
                "Aporte mensal (R$)", min_value=0.0, step=50.0,
                value=float(monthly))
            new_goal = c3.number_input(
                "Meta (R$)", min_value=1.0, step=1000.0, value=float(goal))
            c1, c2, c3 = st.columns(3)
            new_rate_trad = c1.number_input(
                "Tradicional (% a.a.)", min_value=0.0, max_value=500.0,
                step=1.0, value=float(cfg["projection_rate_traditional_pct"]))
            new_rate_pools = c2.number_input(
                "Pools pé no chão, líquido (% a.a.)", min_value=0.0,
                max_value=500.0, step=1.0,
                value=float(cfg["projection_rate_pools_pct"]))
            new_rate_good = c3.number_input(
                "Pools anos bons, líquido (% a.a.)", min_value=0.0,
                max_value=500.0, step=1.0,
                value=float(cfg["projection_rate_pools_good_pct"]))
            if st.form_submit_button("Salvar projeção"):
                # Preserva todas as outras chaves (seeded_positions,
                # meta/câmbio etc.): só as da projeção são substituídas.
                data["settings"] = {
                    **data["settings"],
                    "projection_initial_brl": new_initial,
                    "projection_monthly_brl": new_monthly,
                    "projection_goal_brl": new_goal,
                    "projection_rate_traditional_pct": new_rate_trad,
                    "projection_rate_pools_pct": new_rate_pools,
                    "projection_rate_pools_good_pct": new_rate_good,
                }
                save_data(data)
                st.success("Projeção salva.")
                st.rerun()


def tab_meta(data):
    positions = [p for p in data["positions"] if p.get("active", True)]
    movements = data["movements"]
    settings = data["settings"]
    usd_brl = settings["usd_brl"]
    goal_brl = settings["goal_brl_per_day"]

    total_capital = sum(_f(p["capital_invested"]) for p in positions)
    total_patrimony = sum(position_patrimony(p) for p in positions)
    total_fees = sum(position_fees_total(p) for p in positions)
    net = total_patrimony - total_capital
    # Estimativa principal: APR atual de cada posição (não zera após
    # coleta/reabertura). Sem APR informado, cai para a média
    # histórica de fees/idade como reserva.
    per_day_apr = fees_per_day_apr(positions)
    apr_weighted = weighted_apr_pct(positions)
    total_principal_now = sum(_f(p["current_value"]) for p in positions)
    per_day_usd = per_day_apr if per_day_apr > 0 else fees_per_day(
        positions, movements)
    per_day_brl = per_day_usd * usd_brl
    progress = (per_day_brl / goal_brl * 100.0) if goal_brl > 0 else 0.0
    next_goal_brl = next((g for g in GOAL_LADDER_BRL if g > per_day_brl),
                         goal_brl)
    needed = capital_needed_for_goal(
        next_goal_brl / usd_brl if usd_brl else 0, per_day_usd,
        total_principal_now if per_day_apr > 0 else total_capital)
    in_count = sum(1 for p in positions if in_range(p))
    collected_30d = collected_last_days(movements, 30)

    st.subheader("🎯 Meta de coleta de taxas")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Fees/dia (estimativa)", fmt_brl(per_day_brl),
              delta=f"{fmt_usd(per_day_usd)}/dia")
    c2.metric("Meta", f"{fmt_brl(goal_brl)}/dia",
              delta=f"{progress:.0f}% da meta")
    c3.metric(f"Capital p/ próxima meta ({fmt_brl(next_goal_brl)}/dia)",
              fmt_brl(needed * usd_brl) if needed else "—",
              delta=(fmt_usd(needed) + " no APR médio atual"
                     if needed else "informe o APR das posições"))
    c4.metric("Coletado últimos 30 dias", fmt_usd(collected_30d))
    st.progress(min(progress / 100.0, 1.0),
                text=f"Progresso rumo a {fmt_brl(goal_brl)}/dia: {progress:.1f}%")
    if per_day_apr > 0:
        st.caption("Fees/dia = estimativa pelo APR atual de cada posição "
                   f"(valor × APR ÷ 365; APR médio ponderado "
                   f"{fmt_pct(apr_weighted, 1)}). Não zera quando você "
                   "coleta ou reabre a posição — mas é foto do APR de "
                   "hoje: varia com volume, liquidez e tempo na faixa, "
                   "e fora da faixa a coleta para. Atualize o APR de "
                   "cada posição na aba Posições ao conferir na DEX. "
                   "O coletado de 30 dias ao lado é o valor real já "
                   "registrado nas movimentações.")
    else:
        st.caption("Fees/dia = média histórica (fees ÷ idade da posição). "
                   "Informe o APR atual de cada posição na aba Posições "
                   "para a estimativa passar a usar o ritmo de hoje e "
                   "não zerar após coleta/reabertura.")

    st.subheader("📈 Escada de metas (R$/dia em taxas)")
    ladder = []
    for goal in GOAL_LADDER_BRL:
        need_usd = capital_needed_for_goal(
            goal / usd_brl if usd_brl else 0, per_day_usd,
            total_principal_now if per_day_apr > 0 else total_capital)
        ladder.append({
            "Meta": f"{fmt_brl(goal)}/dia",
            "Progresso": fmt_pct(per_day_brl / goal * 100.0 if goal else None),
            "Faltam": fmt_brl(max(goal - per_day_brl, 0.0)) + "/dia",
            "Capital necessário no ritmo atual": (
                fmt_brl(need_usd * usd_brl) if need_usd else "—"),
            "Status": "✅ atingida" if per_day_brl >= goal else "em construção",
        })
    if pd is not None:
        st.dataframe(pd.DataFrame(ladder), width="stretch", hide_index=True)
    else:
        st.table(ladder)
    st.caption("A ideia da escada: consolidar cada degrau antes de subir, "
               "diversificando por faixa de risco — base segura (pools grandes), "
               "moderada/agressiva e um capital degen separado, que pode perder, "
               "para pools extremas. Capital necessário supõe o mesmo ritmo de "
               "fees por real investido; pools de APR maior pedem menos capital, "
               "mas com risco muito maior de IL e de queda do token.")

    st.subheader("🟩 Fees coletadas por dia (por pool)")
    window = st.radio("Período", ["7 dias", "30 dias", "Tudo"],
                      index=1, horizontal=True, key="coletas_janela")
    days_window = {"7 dias": 7, "30 dias": 30}.get(window)
    # Todas as posições (inclusive encerradas, ex.: CHUMP) para a
    # legenda identificar a pool de cada segmento.
    segments = collected_segments(movements, data["positions"],
                                  days_window)
    series = collected_by_day(movements, days_window)
    if segments:
        if pd is not None and alt is not None:
            df_seg = pd.DataFrame([{
                "Data": s["date"].isoformat(),
                "Pool": s["pool"],
                "Fees coletadas (US$)": s["value"],
                "Tipo": s["kind"],
                "Total do dia (US$)": s["day_total"],
            } for s in segments])
            domain, colors = collection_color_scale(
                [s["pool"] for s in segments])
            x_axis = alt.X("Data:T", title="Dia da coleta",
                           axis=alt.Axis(format="%d/%m", labelAngle=0))
            # Camada invisível com todos os dias da janela, para o
            # eixo manter os dias sem coleta (barra zerada).
            layers = []
            if series:
                df_days = pd.DataFrame(
                    [{"Data": d.isoformat(), "zero": 0.0}
                     for d, _ in series])
                layers.append(alt.Chart(df_days).mark_bar(
                    opacity=0).encode(x=x_axis, y=alt.Y("zero:Q")))
            bars = alt.Chart(df_seg).mark_bar(
                cornerRadiusTopLeft=2, cornerRadiusTopRight=2).encode(
                x=x_axis,
                y=alt.Y("Fees coletadas (US$):Q", stack="zero",
                        title="Fees coletadas (US$)"),
                color=alt.Color(
                    "Pool:N", title="Pool",
                    scale=alt.Scale(domain=domain, range=colors),
                    legend=alt.Legend(orient="bottom")),
                order=alt.Order("Pool:N"),
                tooltip=[
                    alt.Tooltip("Data:T", title="Data da coleta",
                                format="%d/%m/%Y"),
                    alt.Tooltip("Pool:N", title="Pool"),
                    alt.Tooltip("Fees coletadas (US$):Q",
                                title="Valor desta coleta (US$)",
                                format=".2f"),
                    alt.Tooltip("Tipo:N", title="Tipo"),
                    alt.Tooltip("Total do dia (US$):Q",
                                title="Total do dia (US$)",
                                format=".2f")])
            layers.append(bars)
            # Total do dia escrito acima de cada barra empilhada.
            day_totals = {}
            for s in segments:
                day_totals[s["date"]] = s["day_total"]
            df_tot = pd.DataFrame([{
                "Data": d.isoformat(), "Total": v,
                "Rótulo": fmt_usd(v),
            } for d, v in sorted(day_totals.items())])
            layers.append(alt.Chart(df_tot).mark_text(
                dy=-6, fontSize=11, color="#dddddd").encode(
                x=x_axis, y=alt.Y("Total:Q"), text="Rótulo:N"))
            chart = layers[0]
            for layer in layers[1:]:
                chart = chart + layer
            st.altair_chart(chart.properties(height=280),
                            use_container_width=True)
        elif pd is not None:
            pivot = {}
            for s in segments:
                pivot.setdefault(s["date"].isoformat(), {})[
                    s["pool"]] = s["value"]
            st.bar_chart(pd.DataFrame(pivot).T.fillna(0.0))
        total_window = sum(s["value"] for s in segments)
        best = max(segments, key=lambda s: s["value"])
        best_day, best_day_total = max(
            ((s["date"], s["day_total"]) for s in segments),
            key=lambda item: item[1])
        st.caption(
            f"Total no período: {fmt_usd(total_window)} · maior coleta "
            f"individual: {fmt_usd(best['value'])} ({best['pool']}) em "
            f"{best['date'].strftime('%d/%m/%Y')} · maior dia somando "
            f"as pools: {fmt_usd(best_day_total)} em "
            f"{best_day.strftime('%d/%m/%Y')}. Cada cor é uma pool: "
            "coletas de pools diferentes no mesmo dia empilham na "
            "mesma barra, e o número acima dela é o total do dia.")
        if pd is not None:
            st.dataframe(pd.DataFrame([{
                "Data da coleta": s["date"].strftime("%d/%m/%Y"),
                "Pool": s["pool"],
                "Valor": fmt_usd(s["value"]),
                "Tipo": s["kind"],
                "Total do dia": fmt_usd(s["day_total"]),
            } for s in segments]), width="stretch", hide_index=True)
    else:
        st.info("Nenhuma coleta registrada neste período ainda.")
    st.caption("📝 Como ler: a barra marca a DATA DA COLETA, não o "
               "período em que as taxas foram geradas — taxa que "
               "acumulou por semanas aparece inteira no dia em que "
               "você coletou. De onde vêm os dados: das movimentações "
               "de coleta registradas aqui no painel (por você ou "
               "pelas atualizações combinadas). O painel não lê a "
               "blockchain sozinho — a barra aparece quando a coleta "
               "é registrada na aba Movimentações. Dia sem barra = "
               "nenhuma coleta registrada naquele dia (as taxas podem "
               "estar acumulando na pool).")

    st.subheader("💰 PnL geral (todas as posições ativas)")
    total_principal = sum(_f(p["current_value"]) for p in positions)
    total_outside = sum(_f(p.get("outside_balance_usd")) for p in positions)
    fees_pending = sum(_f(p["fees_accumulated"]) for p in positions)
    fees_collected = sum(_f(p["fees_collected"]) for p in positions)
    total_gas = sum(_f(m.get("gas_usd")) for m in movements)
    principal_change = total_principal - total_capital
    pnl_total = total_principal + total_outside + fees_pending \
        + fees_collected - total_gas - total_capital
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total investido", fmt_usd(total_capital),
              delta=fmt_brl(total_capital * usd_brl))
    c2.metric("Principal atual", fmt_usd(total_principal),
              delta=f"{fmt_usd(principal_change)} vs investido")
    c3.metric("Fees pendentes + coletadas",
              fmt_usd(fees_pending + fees_collected),
              delta=f"pendentes {fmt_usd(fees_pending)} · "
                    f"coletadas {fmt_usd(fees_collected)}")
    c4.metric("Gas registrado", fmt_usd(total_gas))
    c1, c2, c3 = st.columns(3)
    c1.metric("PnL total", fmt_usd(pnl_total),
              delta=fmt_brl(pnl_total * usd_brl))
    c2.metric("PnL % sobre investido",
              fmt_pct(pnl_total / total_capital * 100.0
                      if total_capital else None, 2))
    c3.metric("Saldo fora das pools", fmt_usd(total_outside),
              delta="troco/reserva do capital")
    st.caption("PnL = principal atual + saldo fora das pools + fees "
               "pendentes + fees coletadas − gas registrado − total "
               "investido. O principal varia com o "
               "preço dos tokens (desvalorização/valorização) e as fees "
               "pendentes também, até coletar. Fees já coletadas e "
               "reinvestidas numa posição nova entram pelo principal/"
               "saldo fora (não somam de novo como coletadas, senão "
               "contaria duas vezes); o histórico fica nas "
               "movimentações. Gas só entra se registrado "
               "nas movimentações — hoje quase tudo está zerado, então o "
               "PnL real é um pouco menor que o exibido.")
    pnl_rows = []
    for pos in positions:
        gas_pos = sum(_f(m.get("gas_usd")) for m in movements
                      if m.get("position_id") == pos.get("id"))
        pnl_pos = (_f(pos["current_value"])
                   + _f(pos.get("outside_balance_usd"))
                   + position_fees_total(pos)
                   - gas_pos - _f(pos["capital_invested"]))
        pnl_rows.append({
            "Posição": f"{pos['pool']} ({pos['network']})",
            "Investido": fmt_usd(pos["capital_invested"]),
            "Principal atual": fmt_usd(pos["current_value"]),
            "Saldo fora": fmt_usd(pos.get("outside_balance_usd")),
            "Fees pendentes": fmt_usd(pos["fees_accumulated"]),
            "Fees coletadas": fmt_usd(pos["fees_collected"]),
            "Gas": fmt_usd(gas_pos),
            "PnL": fmt_usd(pnl_pos),
            "PnL %": fmt_pct(position_roi_pct(pos), 2),
        })
    if pd is not None and pnl_rows:
        st.dataframe(pd.DataFrame(pnl_rows), width="stretch",
                     hide_index=True)
    elif pnl_rows:
        st.table(pnl_rows)

    st.subheader("🧾 Retorno realizado (desde o início)")
    all_mov_dates = [parse_date(m.get("date")) for m in movements]
    all_mov_dates = [d for d in all_mov_dates if d]
    first_day = min(all_mov_dates) if all_mov_dates else None
    period_days = (date.today() - first_day).days if first_day else None
    profit_usd = total_patrimony - total_capital
    collected_total = sum(_f(m.get("fees_usd")) for m in movements
                          if m.get("action") == "coleta")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Capital acumulado (posições ativas)", fmt_usd(total_capital),
              delta=fmt_brl(total_capital * usd_brl))
    c2.metric("Patrimônio atual", fmt_usd(total_patrimony),
              delta=fmt_brl(total_patrimony * usd_brl))
    c3.metric("Lucro no período", fmt_usd(profit_usd),
              delta=fmt_brl(profit_usd * usd_brl))
    c4.metric("Retorno no período",
              fmt_pct(profit_usd / total_capital * 100.0
                      if total_capital else None, 2),
              delta=(f"desde {first_day.strftime('%d/%m/%Y')} "
                     f"({period_days} dias)" if first_day else "—"))
    c1, c2 = st.columns(2)
    c1.metric("Fees coletadas (total registrado)", fmt_usd(collected_total))
    c2.metric("Fees coletadas (últimos 30 dias)", fmt_usd(collected_30d))
    st.caption("Lucro = patrimônio atual (principal + saldo fora + fees "
               "pendentes/coletadas das posições ativas) − capital "
               "acumulado. ⚠️ Sem APR anualizado aqui de propósito: os "
               "aportes entraram aos poucos (o maior foi em 25/12), "
               "então anualizar o retorno do período inflaria ou "
               "achataria o número conforme o mês. O retorno % é do "
               "período inteiro; o ritmo de hoje é o fees/dia pelo APR "
               "atual, no topo desta aba. Gas registrado entra no PnL "
               "detalhado acima.")

    st.subheader("Resumo do portfólio")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Capital em pools", fmt_usd(total_capital))
    c2.metric("Fees (acumuladas + coletadas)", fmt_usd(total_fees))
    # Patrimônio = principal atual + TODAS as fees (corrige o card antigo,
    # que mostrava só o principal com delta de sinal confuso).
    c3.metric("Patrimônio atual", fmt_usd(total_patrimony),
              delta=f"{fmt_usd(net)} vs capital")
    c4.metric("Posições na faixa", f"{in_count} / {len(positions)}")

    _projection_section(data, total_patrimony, usd_brl)

    with st.expander("🔄 Ajustar ciclo 4+1 (quinta, meta, semente e acumulado)"):
        cycle = strategy_cycle_summary(data)
        st.caption("A quinta é identificada por um trecho do nome/par da "
                   "posição ativa. Ao fechar a quinta, troque esse trecho "
                   "para a próxima pool de risco ou deixe um nome que não "
                   "exista para o card mostrar a quinta zerada e a semente.")
        with st.form("strategy_cycle_form"):
            fifth_match = st.text_input(
                "Trecho que identifica a quinta pool",
                value=str(settings.get("strategy_fifth_match")
                          or STRATEGY_FIFTH_MATCH_DEFAULT))
            c1, c2, c3 = st.columns(3)
            main_target = c1.number_input(
                "Pools principais na meta", min_value=1.0, max_value=10.0,
                step=1.0, value=float(cycle["main_target_count"]))
            fifth_target = c2.number_input(
                "Meta da quinta (US$)", min_value=0.0, step=5.0,
                value=float(cycle["target_usd"]))
            accumulated_new = c3.number_input(
                "Acumulado p/ próximo aporte (R$)", min_value=0.0,
                step=1.0, value=float(cycle["accumulated_new_brl"]))
            c1, c2 = st.columns(2)
            seed_target = c1.number_input(
                "Semente da nova quinta (US$)", min_value=0.0, step=1.0,
                value=float(cycle["seed_target_usd"]))
            seed_accumulated = c2.number_input(
                "Semente já acumulada (US$)", min_value=0.0, step=0.5,
                value=float(cycle["seed_accumulated_usd"]))
            if st.form_submit_button("Salvar ciclo 4+1"):
                data["settings"] = {
                    **data["settings"],
                    "strategy_fifth_match": fifth_match.strip(),
                    "strategy_main_target_count": main_target,
                    "strategy_fifth_target_usd": fifth_target,
                    "strategy_seed_target_usd": seed_target,
                    "strategy_seed_accumulated_usd": seed_accumulated,
                    "strategy_accumulated_new_brl": accumulated_new,
                }
                save_data(data)
                st.success("Ciclo 4+1 salvo.")
                st.rerun()

    with st.expander("⚙️ Ajustar meta e câmbio"):
        with st.form("settings_form"):
            c1, c2 = st.columns(2)
            new_goal = c1.number_input("Meta (R$/dia)", min_value=0.01, step=0.5,
                                       value=float(goal_brl))
            new_rate = c2.number_input("USD/BRL", min_value=0.01, step=0.01,
                                       value=float(usd_brl))
            if st.form_submit_button("Salvar"):
                data["settings"] = {**data["settings"],
                                    "goal_brl_per_day": new_goal,
                                    "usd_brl": new_rate}
                save_data(data)
                st.success("Configurações salvas.")
                st.rerun()


def tab_positions(data):
    positions = data["positions"]
    if positions:
        rows = []
        for pos in positions:
            down, up = range_distances_pct(pos)
            apr = _f(pos.get("current_apr_pct"))
            fees_day = (_f(pos.get("current_value")) * apr / 100.0 / 365.0
                        if apr > 0 and pos.get("active", True) else None)
            rows.append({
                "Rede": pos["network"], "Protocolo": pos["protocol"],
                "Par": pos["pool"], "Tipo": pos["type"],
                "Fee tier": fmt_pct(pos["fee_tier"], 2) if pos["fee_tier"] else "—",
                "Capital": fmt_usd(pos["capital_invested"]),
                "Principal atual": fmt_usd(pos["current_value"]),
                "Saldo fora": fmt_usd(pos.get("outside_balance_usd")),
                "Fees acum.": fmt_usd(pos["fees_accumulated"]),
                "Fees colet.": fmt_usd(pos["fees_collected"]),
                "Patrimônio": fmt_usd(position_patrimony(pos)),
                "Resultado": fmt_usd(position_net_result(pos)),
                "ROI": fmt_pct(position_roi_pct(pos), 2),
                "APR atual": fmt_pct(apr, 2) if apr > 0 else "—",
                "Fees/dia (est. APR)": fmt_usd(fees_day) if fees_day is not None else "—",
                "Faixa": (f"{pos['range_min']:,.2f} – {pos['range_max']:,.2f}"
                          if pos["range_min"] and pos["range_max"] else "—"),
                "Preço atual": f"{pos['current_price']:,.2f}" if pos["current_price"] else "—",
                "Dist. piso": fmt_pct(down), "Dist. teto": fmt_pct(up),
                "Na faixa?": "✅ Sim" if in_range(pos) else "❌ Fora",
                "Ativa": "Sim" if pos.get("active", True) else "Não",
            })
        if pd is not None:
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        else:
            st.table(rows)
        st.caption("Atualize preço atual, valor e APR atual na edição abaixo "
                   "para manter distância da faixa e fees/dia confiáveis. "
                   "Fees/dia é estimativa pelo APR atual da DEX, não média "
                   "do passado.")
    else:
        st.info("Nenhuma posição cadastrada ainda.")

    with st.expander("➕ Adicionar nova posição"):
        with st.form("add_position_form"):
            fields = _position_form_fields("add")
            if st.form_submit_button("Salvar posição"):
                if fields["protocol"] and fields["pool"]:
                    data["positions"].append(normalize_position(
                        {"id": _new_id(), **fields}))
                    save_data(data)
                    st.success("Posição adicionada.")
                    st.rerun()
                else:
                    st.error("Preencha protocolo e par.")

    if positions:
        st.subheader("✏️ Editar / excluir posição")
        # Seleção por ID (rótulo só para exibição): corrige o bug antigo de
        # duas posições com mesmo protocolo+par editarem a linha errada.
        labels = {pos["id"]: position_label(pos) for pos in positions}
        selected_id = st.selectbox("Posição", list(labels.keys()),
                                   format_func=lambda pid: labels[pid])
        selected = next(p for p in positions if p["id"] == selected_id)
        with st.form("edit_position_form"):
            fields = _position_form_fields(f"edit_{selected_id[:8]}", selected)
            confirm_delete = st.checkbox("Confirmo a exclusão desta posição")
            c1, c2 = st.columns(2)
            update = c1.form_submit_button("💾 Atualizar")
            delete = c2.form_submit_button("🗑️ Excluir")
            if update:
                selected.update(fields)
                save_data(data)
                st.success("Posição atualizada.")
                st.rerun()
            if delete:
                if confirm_delete:
                    data["positions"] = [p for p in positions if p["id"] != selected_id]
                    save_data(data)
                    st.warning("Posição excluída (movimentações foram mantidas).")
                    st.rerun()
                else:
                    st.error("Marque a confirmação para excluir.")


def tab_movements(data):
    positions = data["positions"]
    labels = {p["id"]: position_label(p) for p in positions}
    movements = sorted(data["movements"], key=lambda m: m.get("date") or "",
                       reverse=True)

    total_collected = sum(_f(m["fees_usd"]) for m in movements
                          if m["action"] == "coleta")
    total_gas = sum(_f(m["gas_usd"]) for m in movements)
    c1, c2, c3 = st.columns(3)
    c1.metric("Fees coletadas (movimentações)", fmt_usd(total_collected))
    c2.metric("Gas total registrado", fmt_usd(total_gas))
    c3.metric("Movimentações", str(len(movements)))

    if movements:
        rows = [{
            "Data": m["date"], "Posição": labels.get(m["position_id"], m["position_id"][:8]),
            "Ação": m["action"], "Valor (US$)": fmt_usd(m["amount_usd"]),
            "Fees (US$)": fmt_usd(m["fees_usd"]), "Gas (US$)": fmt_usd(m["gas_usd"]),
            "Tx": (m["tx_hash"][:14] + "…") if len(m["tx_hash"]) > 14 else m["tx_hash"],
            "Obs.": m["notes"],
        } for m in movements]
        if pd is not None:
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        else:
            st.table(rows)

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=[
            "id", "position_id", "position", "date", "action", "amount_usd",
            "fees_usd", "gas_usd", "tx_hash", "notes"])
        writer.writeheader()
        for m in movements:
            writer.writerow({**m, "position": labels.get(m["position_id"], "")})
        st.download_button("⬇️ Exportar movimentações (CSV)",
                           buffer.getvalue().encode("utf-8"),
                           file_name="movimentacoes_pools.csv", mime="text/csv")
    else:
        st.info("Nenhuma movimentação registrada ainda.")

    if not positions:
        st.info("Cadastre uma posição antes de lançar movimentações.")
        return
    with st.expander("➕ Registrar movimentação", expanded=not movements):
        with st.form("add_movement_form"):
            position_id = st.selectbox("Posição", list(labels.keys()),
                                       format_func=lambda pid: labels[pid])
            c1, c2 = st.columns(2)
            when = c1.date_input("Data", value=date.today())
            action = c2.selectbox("Ação", ACTIONS)
            c1, c2, c3 = st.columns(3)
            amount = c1.number_input("Valor (US$)", min_value=0.0, step=1.0)
            fees = c2.number_input("Fees (US$)", min_value=0.0, step=0.1)
            gas = c3.number_input("Gas (US$)", min_value=0.0, step=0.01)
            tx_hash = st.text_input("Hash/link da transação (opcional)")
            notes = st.text_input("Observações")
            sync = st.checkbox(
                "Atualizar a posição (coleta soma em fees coletadas e abate das "
                "acumuladas; abertura/aumento soma no capital; retirada abate)",
                value=True)
            if st.form_submit_button("Salvar movimentação"):
                data["movements"].append(normalize_movement({
                    "id": _new_id(), "position_id": position_id,
                    "date": when.isoformat(), "action": action,
                    "amount_usd": amount, "fees_usd": fees, "gas_usd": gas,
                    "tx_hash": tx_hash.strip(), "notes": notes.strip(),
                }))
                if sync:
                    pos = next(p for p in positions if p["id"] == position_id)
                    if action == "coleta":
                        pos["fees_collected"] = _f(pos["fees_collected"]) + fees
                        pos["fees_accumulated"] = max(
                            0.0, _f(pos["fees_accumulated"]) - fees)
                    elif action in ("abertura", "aumento"):
                        pos["capital_invested"] = _f(pos["capital_invested"]) + amount
                    elif action == "retirada":
                        pos["capital_invested"] = max(
                            0.0, _f(pos["capital_invested"]) - amount)
                    elif action == "fechamento":
                        pos["active"] = False
                save_data(data)
                st.success("Movimentação registrada.")
                st.rerun()


RISK_PRESETS = {
    "🟢 Base segura": {
        "desc": "Pools grandes e líquidas (Base/DefiLlama, TVL ≥ US$ 1 mi). APR "
                "modesto, menor risco de token/liquidez. É o alicerce da meta.",
        "base_min_tvl": 1_000_000.0, "base_min_apr": 0.0,
        "dg_min_tvl": 100_000.0, "dg_min_vol": 100_000.0, "dg_min_apr": 0.0,
    },
    "🟡 Moderada": {
        "desc": "Pools médias (TVL ≥ US$ 100 mil na base; radar a partir de "
                "US$ 50 mil). Mais APR, mais IL e mais atenção à faixa.",
        "base_min_tvl": 100_000.0, "base_min_apr": 0.0,
        "dg_min_tvl": 50_000.0, "dg_min_vol": 50_000.0, "dg_min_apr": 0.0,
    },
    "🟠 Agressiva": {
        "desc": "Pools menores e voláteis (radar a partir de US$ 10 mil de "
                "TVL). APR alto, rebalanceamento frequente, IL relevante.",
        "base_min_tvl": 50_000.0, "base_min_apr": 0.0,
        "dg_min_tvl": 10_000.0, "dg_min_vol": 10_000.0, "dg_min_apr": 0.0,
    },
    "🔴 Degen (capital separado)": {
        "desc": "Pools minúsculas com APR de milhares de % (TVL a partir de "
                "US$ 1 mil). Só com capital separado que você pode perder "
                "inteiro: token pode cair 70–100% em horas.",
        "base_min_tvl": 50_000.0, "base_min_apr": 0.0,
        "dg_min_tvl": 1_000.0, "dg_min_vol": 0.0, "dg_min_apr": 0.0,
    },
}


def _apply_risk_preset():
    preset = RISK_PRESETS.get(st.session_state.get("risk_preset"), {})
    for key in ("base_min_tvl", "base_min_apr",
                "dg_min_tvl", "dg_min_vol", "dg_min_apr"):
        if key in preset:
            st.session_state[key] = preset[key]


def _opp_defaults():
    defaults = {
        "risk_preset": "🔴 Degen (capital separado)",
        "base_chain": BASE_CHAIN_OPTIONS[0],
        "base_sort": "Fees/dia p/ seu aporte",
        "base_aporte_brl": 100.0, "base_min_vol": 100_000.0,
        "dg_network": "Robinhood Chain", "dg_source": "Em alta (trending)",
        "dg_pages": 3, "dg_min_txns": 0, "dg_exclude_dd": True,
        "dg_aporte": 100.0, "dg_sort": "Fees/dia p/ seu aporte",
        "corr_chain": "todas", "corr_min_tvl": 100_000.0,
        "corr_aporte_brl": 100.0, "corr_sort": "Fees/dia p/ seu aporte",
        "stk_network": "Robinhood Chain",
        "stk_tickers": list(STOCK_DEFAULT_TICKERS),
        "stk_min_tvl": 10_000.0, "stk_aporte_brl": 100.0,
        "stk_sort": "Fees/dia p/ seu aporte",
    }
    defaults.update({k: v for k, v in
                     RISK_PRESETS[defaults["risk_preset"]].items()
                     if k != "desc"})
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def _tab_opp_base(data):
    st.caption("Pools grandes e estabelecidas via DefiLlama Yields "
               "(a BaniPool saiu: ficou fora do ar/instável). Redes "
               "baratas por padrão; Ethereum só escolhendo à mão, "
               "pelo gas. **APY base** é só fees; **APY reward** é "
               "incentivo temporário, em coluna separada e fora do "
               "fees/dia. APY é foto anualizada do ritmo recente, "
               "sem descontar IL/custos — use como filtro e confirme "
               "na DEX antes de movimentar.")
    # Sessão antiga pode ter valores da versão anterior nos widgets.
    if st.session_state.get("base_chain") not in BASE_CHAIN_OPTIONS:
        st.session_state["base_chain"] = BASE_CHAIN_OPTIONS[0]
    if st.session_state.get("base_sort") not in (
            "Fees/dia p/ seu aporte", "APY base (fees)",
            "Volume/TVL", "Volume 24h", "TVL"):
        st.session_state["base_sort"] = "Fees/dia p/ seu aporte"
    c1, c2, c3, c4 = st.columns(4)
    chain = c1.selectbox("Rede", BASE_CHAIN_OPTIONS, key="base_chain")
    min_tvl = c2.number_input("TVL mínimo (US$)", min_value=0.0,
                              step=10000.0, key="base_min_tvl")
    min_volume = c3.number_input("Volume 24h mínimo (US$)",
                                 min_value=0.0, step=10000.0,
                                 key="base_min_vol")
    aporte_brl = c4.number_input("Seu aporte planejado (R$)",
                                 min_value=0.0, step=10.0,
                                 key="base_aporte_brl")
    c1, c2 = st.columns(2)
    min_apr_pct = c1.number_input("APY base (fees) mínimo (%)",
                                  min_value=0.0, step=1.0,
                                  key="base_min_apr")
    sort_by = c2.selectbox(
        "Ordenar por",
        ["Fees/dia p/ seu aporte", "APY base (fees)", "Volume/TVL",
         "Volume 24h", "TVL"],
        key="base_sort")
    if st.button("🔄 Atualizar DefiLlama (cache de 10 min)",
                 key="base_refresh"):
        _cached_fetch_base.clear()
        _cached_defillama_payload.clear()

    chains = (tuple(BASE_CHEAP_CHAINS)
              if chain == BASE_CHAIN_OPTIONS[0] else (chain,))
    try:
        with st.spinner("Consultando a DefiLlama Yields..."):
            rows = _cached_fetch_base(chains, float(min_tvl),
                                      float(min_volume))
    except Exception as exc:
        st.error(str(exc))
        st.markdown("Consulta manual: "
                    "[defillama.com/yields](https://defillama.com/yields) "
                    "— filtre por rede e TVL; as outras seções do "
                    "painel seguem funcionando.")
        return

    usd_brl = (data.get("settings") or {}).get("usd_brl") \
        or DEFAULT_USD_BRL
    enriched = [{**r, **base_metrics(r, aporte_brl, usd_brl)}
                for r in rows
                if (r["apy_base_pct"] or 0) >= min_apr_pct]
    sort_keys = {"Fees/dia p/ seu aporte": "fees_day_brl",
                 "APY base (fees)": "apy_base_pct",
                 "Volume/TVL": "volume_tvl",
                 "Volume 24h": "volume_24h_usd",
                 "TVL": "tvl_usd"}
    key = sort_keys[sort_by]
    enriched.sort(key=lambda r: (r.get(key) is not None,
                                 r.get(key) or 0), reverse=True)
    total_found = len(enriched)
    enriched = enriched[:100]

    if not enriched:
        st.info("Nenhuma pool da Base passou nos filtros nessa rede. "
                "Tente 'todas (redes baratas)' ou reduza TVL/volume "
                "mínimos.")
        return

    def _brl_day(v):
        return f"R$ {v:,.4f}" if v is not None else "—"

    display = [{
        "Pool": r["pool"], "Protocolo": r["protocol"],
        "Rede": r["chain"],
        "Fee tier": r["fee_tier"] if r["fee_tier"] else "—",
        "TVL": fmt_usd(r["tvl_usd"]),
        "Volume 24h": fmt_usd(r["volume_24h_usd"]),
        "Vol/TVL": (f"{r['volume_tvl']:.2f}x"
                    if r["volume_tvl"] is not None else "—"),
        "APY base (fees)": fmt_pct(r["apy_base_pct"], 2),
        "APY reward": fmt_pct(r["apy_reward_pct"], 2),
        "APY base 7d": fmt_pct(r["apy_base_7d_pct"], 2),
        "Fees/dia p/ seu aporte": _brl_day(r["fees_day_brl"]),
        "% da pool seria sua": fmt_pct(r["share_pct"], 4),
        "Capital p/ R$ 1/dia": fmt_brl(r["capital_for_1_brl_day"]),
        "Alerta": "⚠️ reward domina" if r["reward_dominates"] else "",
        "Adicionar liquidez": r.get("dex_link"),
        "Fonte dos dados": r.get("source_link"),
    } for r in enriched]
    if pd is not None:
        st.dataframe(
            pd.DataFrame(display), width="stretch", hide_index=True,
            column_config={
                "Adicionar liquidez": st.column_config.LinkColumn(
                    "Adicionar liquidez", display_text="Abrir pool ↗"),
                "Fonte dos dados": st.column_config.LinkColumn(
                    "Fonte dos dados", display_text="Ver fonte ↗"),
            })
    else:
        st.table(display)
    st.caption(
        f"Mostrando {len(enriched)} de {total_found} pools que "
        "passaram nos filtros. Como ler: **Fees/dia p/ seu aporte** "
        "= aporte em R$ × APY base ÷ 365 (ex.: R$ 100 a 38,7% ≈ "
        "R$ 0,1060/dia) e **Capital p/ R$ 1/dia** = 36.500 ÷ APY "
        "base. Só fees: APY reward (incentivo temporário) fica fora "
        "da conta, e compare o APY base de 7 dias para não julgar "
        "por um dia só. Supõe manter o ritmo recente e ficar dentro "
        "da faixa — cenário otimista, antes de IL e custos. A "
        "DefiLlama **não traz o endereço da pool**, só os tokens: "
        "**Adicionar liquidez** na Uniswap v3 já abre a criação de "
        "posição com os dois tokens e o fee tier certos; nos outros "
        "protocolos abre a página de pools da DEX p/ buscar pelo "
        "endereço do token (célula vazia = sem link direto "
        "confiável). **Fonte dos dados** abre a página da pool na "
        "DefiLlama. Antes de conectar a carteira ou assinar, "
        "confira rede, par, fee tier e endereço — link é "
        "conveniência, não recomendação.")
    _render_save_favorite(data, enriched, "base", "opp_base")



def _tab_opp_degen(data):
    st.warning(
        "⚠️ **Radar Degen:** APR de milhares de % é aritmética de TVL "
        "minúsculo (volume × fee × 365 ÷ TVL), anualizando só 24h. O token "
        "pode cair 70–100%, a liquidez de saída pode sumir, o volume pode "
        "ser wash/bot e fee dinâmica/hook de Uniswap V4 pode mudar a regra "
        "do jogo. Linhas marcadas **fee dinâmica** (Ramses, Aero "
        "Slipstream) mostram APR/fees com **≤**: é TETO teórico, não "
        "estimativa. Use só capital separado que pode perder inteiro e "
        "confirme contrato, holders e liquidez antes de entrar.")
    c1, c2, c3, c4 = st.columns(4)
    network_label = c1.selectbox("Rede", list(GECKO_NETWORKS),
                                 key="dg_network")
    source_label = c2.selectbox("Fonte", list(GECKO_SOURCES), key="dg_source")
    pages = c3.slider("Páginas (20 pools/página)", 1, 5, key="dg_pages")
    aporte = c4.number_input("Seu aporte planejado (US$)", min_value=0.0,
                             step=10.0, key="dg_aporte")
    c1, c2, c3, c4 = st.columns(4)
    min_tvl = c1.number_input("TVL mínimo (US$)", min_value=0.0, step=500.0,
                              key="dg_min_tvl")
    min_vol = c2.number_input("Volume 24h mínimo (US$)", min_value=0.0,
                              step=1000.0, key="dg_min_vol")
    min_apr = c3.number_input("APR estimado mínimo (%)", min_value=0.0,
                              step=100.0, key="dg_min_apr")
    min_txns = c4.number_input("Transações 24h mínimas", min_value=0,
                               step=10, key="dg_min_txns")
    c1, c2 = st.columns(2)
    exclude_dd = c1.checkbox(
        "Excluir queda de 24h abaixo de -70% (como no seu print)",
        key="dg_exclude_dd")
    sort_by = c2.selectbox(
        "Ordenar por",
        ["Fees/dia p/ seu aporte", "APR ajustado ao aporte", "APR bruto",
         "Volume/TVL", "TVL"],
        key="dg_sort")
    if st.button("🔄 Atualizar GeckoTerminal (cache de 5 min)"):
        _cached_fetch_gecko.clear()

    slug = GECKO_NETWORKS[network_label]
    try:
        with st.spinner("Consultando o GeckoTerminal..."):
            rows = _cached_fetch_gecko(slug, GECKO_SOURCES[source_label],
                                       int(pages))
    except Exception as exc:
        st.error(str(exc))
        st.markdown("Consulta manual: "
                    f"[geckoterminal.com/{slug}/pools]"
                    f"(https://www.geckoterminal.com/{slug}/pools).")
        return

    enriched = []
    for row in rows:
        if (row["tvl_usd"] or 0) < min_tvl:
            continue
        if (row["volume_24h_usd"] or 0) < min_vol:
            continue
        if min_apr > 0 and (row["fee_apr_pct"] is None
                            or row["fee_apr_pct"] < min_apr):
            continue
        if (row["txns_24h"] or 0) < min_txns:
            continue
        if exclude_dd and row["change_24h_pct"] is not None \
                and row["change_24h_pct"] < -70:
            continue
        enriched.append({**row, **degen_metrics(row, aporte),
                         "risco": risk_tier(row)})

    sort_keys = {
        "Fees/dia p/ seu aporte": "fees_day_aporte_usd",
        "APR ajustado ao aporte": "apr_ajustado_pct",
        "APR bruto": "fee_apr_pct",
        "Volume/TVL": "volume_tvl",
        "TVL": "tvl_usd",
    }
    key = sort_keys[sort_by]
    enriched.sort(key=lambda r: (r.get(key) is not None, r.get(key) or 0),
                  reverse=True)

    if not enriched:
        st.info("Nenhuma pool passou nos filtros. Tente mais páginas, outra "
                "fonte (Em alta/Maior volume/Novas) ou filtros menores.")
        return

    display = [{
        "Risco": r["risco"],
        "Pool": r["pool"],
        "DEX": r["dex"] + (" · fee dinâmica"
                           if is_dynamic_fee_dex(r["dex"]) else ""),
        "Fee tier": (fmt_pct(r["fee_pct"], 3)
                     + (" dinâmica (teto)"
                        if is_dynamic_fee_dex(r["dex"]) else ""))
                    if r["fee_pct"] is not None else "dinâmica/?",
        "APR 24h bruto": fmt_ceiling(fmt_big_pct(r["fee_apr_pct"]), r),
        "APR ajustado ao aporte": fmt_ceiling(
            fmt_big_pct(r["apr_ajustado_pct"]), r),
        "Fees/dia p/ seu aporte": fmt_ceiling(
            fmt_usd(r["fees_day_aporte_usd"]), r),
        "% da pool seria sua": fmt_pct(r["share_pct"], 2),
        "TVL": fmt_usd(r["tvl_usd"]),
        "Volume 24h": fmt_usd(r["volume_24h_usd"]),
        "Fees 24h (pool)": fmt_ceiling(fmt_usd(r["fees_24h_usd"]), r),
        "Vol/TVL": f"{r['volume_tvl']:.2f}x"
                   if r["volume_tvl"] is not None else "—",
        "Variação 24h": fmt_pct(r["change_24h_pct"]),
        "Idade": fmt_age(r["age_days"]),
        "Txns 24h": r["txns_24h"] if r["txns_24h"] is not None else "—",
        "Adicionar liquidez": r.get("dex_link"),
        "Fonte dos dados": r.get("source_link"),
    } for r in enriched]
    if pd is not None:
        st.dataframe(
            pd.DataFrame(display), width="stretch", hide_index=True,
            column_config={
                "Adicionar liquidez": st.column_config.LinkColumn(
                    "Adicionar liquidez", display_text="Abrir pool ↗"),
                "Fonte dos dados": st.column_config.LinkColumn(
                    "Fonte dos dados", display_text="Ver fonte ↗"),
            })
    else:
        st.table(display)
    st.caption(
        "Como ler: **APR bruto** = volume 24h × fee × 365 ÷ TVL (só quando "
        "o fee tier aparece no nome da pool). **≤ = teto teórico** nas "
        "linhas de **fee dinâmica** (Ramses, Aero Slipstream): o cálculo "
        "usa a tier estática do GeckoTerminal e supõe 100% das fees para "
        "o LP, mas a fee real oscila abaixo da tier, pode haver split "
        "com o protocolo (ex.: 75% LP / 25% buybacks na PONS/WETH da "
        "Ramses em 19/12/2026, com fee de 0,18% na tela contra tier de "
        "1%) e recompensas separadas — o split varia por pool, então "
        "nenhum percentual fixo é descontado aqui. Confira fee real, "
        "split, recompensas e APR na tela da DEX antes de entrar. "
        "**APR ajustado** e **fees/dia p/ seu aporte** já "
        "descontam a diluição do seu próprio dinheiro: fees24h × aporte ÷ "
        "(TVL + aporte), supondo fatia proporcional do TVL. Faixa "
        "concentrada pode coletar mais enquanto estiver no range, mas o "
        "IL e a queda do token podem engolir as fees em minutos. "
        "**Adicionar liquidez** abre a pool na DEX (na Uniswap v3 já "
        "na criação de posição com tokens e fee certos; em "
        "Ramses e Aero (antiga Aerodrome) já abrem a pool exata "
        "pelo endereço+rede; Raydium/Meteora/Orca/Camelot abrem a "
        "página de pools da DEX p/ buscar pelo endereço; célula "
        "vazia = DEX "
        "sem link direto confiável, use a fonte). **Fonte dos "
        "dados** abre a pool no GeckoTerminal. Antes de conectar a "
        "carteira ou assinar, confira rede, par, fee tier e "
        "endereço do contrato — nome igual não significa token "
        "igual. Fonte: API pública do GeckoTerminal.")
    _render_save_favorite(data, enriched, "degen", "opp_degen")


def _tab_opp_correlated(data):
    st.caption(
        "Pares com pouca disparidade entre os tokens — sem ser "
        "USDT/USDC nem stablecoin: ETH/wstETH, SOL/JitoSOL, WBTC/cbBTC, "
        "ouro/ouro. Os dois lados representam quase o mesmo ativo, então "
        "o IL é quase zero e faixa apertada funciona. É a camada entre a "
        "base segura e o degen: menos taxa, muito menos vigilância.")
    st.warning(
        "⚠️ APY é foto anualizada do ritmo recente, **não garantia**. "
        "O risco principal aqui não é o preço cair, é um lado "
        "**descolar** do outro (depeg) ou o emissor quebrar — por isso "
        "só emissor grande e TVL alto. LSTs (wstETH, JitoSOL...) rendem "
        "staking por dentro além das fees; esse rendimento **não** está "
        "incluído no fees/dia abaixo. APY reward é incentivo temporário: "
        "quando ele domina, a pool está pagando para você ficar.")
    c1, c2, c3, c4 = st.columns(4)
    chain = c1.selectbox("Rede", ["todas"] + CORRELATED_CHAINS,
                         key="corr_chain")
    min_tvl = c2.number_input("TVL mínimo (US$)", min_value=0.0,
                              step=10000.0, key="corr_min_tvl")
    aporte_brl = c3.number_input("Seu aporte planejado (R$)",
                                 min_value=0.0, step=10.0,
                                 key="corr_aporte_brl")
    sort_by = c4.selectbox(
        "Ordenar por",
        ["Fees/dia p/ seu aporte", "APY base", "TVL", "Volume 24h"],
        key="corr_sort")
    if st.button("🔄 Atualizar DefiLlama (cache de 10 min)",
                 key="corr_refresh"):
        _cached_fetch_defillama.clear()
        _cached_defillama_payload.clear()

    chains = None if chain == "todas" else (chain,)
    try:
        with st.spinner("Consultando a DefiLlama Yields..."):
            rows = _cached_fetch_defillama(chains, float(min_tvl))
    except Exception as exc:
        st.error(str(exc))
        st.markdown("Consulta manual: "
                    "[defillama.com/yields](https://defillama.com/yields) "
                    "— filtro **No IL**, sem stablecoins.")
        return

    usd_brl = (data.get("settings") or {}).get("usd_brl") or DEFAULT_USD_BRL
    enriched = [{**r, **correlated_metrics(r, aporte_brl, usd_brl)}
                for r in rows]
    sort_keys = {"Fees/dia p/ seu aporte": "fees_day_brl",
                 "APY base": "apy_base_pct", "TVL": "tvl_usd",
                 "Volume 24h": "volume_1d_usd"}
    key = sort_keys[sort_by]
    enriched.sort(key=lambda r: (r.get(key) is not None, r.get(key) or 0),
                  reverse=True)

    if not enriched:
        st.info("Nenhum par correlacionado passou nos filtros nessa rede "
                "(Polygon e Robinhood Chain costumam não ter nenhum com "
                "TVL alto). Tente 'todas' ou reduza o TVL mínimo.")
        return

    def _brl_day(v):
        return f"R$ {v:,.4f}" if v is not None else "—"

    display = [{
        "Par": r["pool"], "Rede": r["chain"], "Protocolo": r["project"],
        "TVL": fmt_usd(r["tvl_usd"]),
        "Volume 24h": fmt_usd(r["volume_1d_usd"]),
        "Volume 7d": fmt_usd(r["volume_7d_usd"]),
        "APY base": fmt_pct(r["apy_base_pct"], 2),
        "APY reward": fmt_pct(r["apy_reward_pct"], 2),
        "Alerta": ("⚠️ reward domina" if r["reward_dominates"]
                   else "⚠️ outlier" if r["outlier"] else ""),
        "Fees/dia p/ seu aporte": _brl_day(r["fees_day_brl"]),
        "% da pool seria sua": fmt_pct(r["share_pct"], 4),
        "Capital p/ R$ 1/dia": fmt_brl(r["capital_for_1_brl_day"]),
        "Adicionar liquidez": r.get("dex_link"),
        "Fonte dos dados": r.get("source_link"),
    } for r in enriched]
    if pd is not None:
        st.dataframe(
            pd.DataFrame(display), width="stretch", hide_index=True,
            column_config={
                "Adicionar liquidez": st.column_config.LinkColumn(
                    "Adicionar liquidez", display_text="Abrir pool ↗"),
                "Fonte dos dados": st.column_config.LinkColumn(
                    "Fonte dos dados", display_text="Ver fonte ↗"),
            })
    else:
        st.table(display)
    st.caption(
        "Como ler: **fees/dia** = aporte × APY base ÷ 365 (só fees, sem "
        "incentivo e sem staking embutido de LST), supondo manter o ritmo "
        "recente e ficar dentro da faixa. **Capital p/ R$ 1/dia** = "
        "36.500 ÷ APY base. Compare com a camada degen: aqui R$ 100 "
        "rende centavos/dia, mas sem vigiar faixa nem temer o token ir "
        "a zero — o preço dos dois lados anda junto. Fonte: API pública "
        "DefiLlama Yields (ilRisk=no, sem stablecoins). "
        "**Adicionar liquidez**: a DefiLlama não traz o endereço da "
        "pool, então na Uniswap v3 o link já abre a criação de posição "
        "com os dois tokens e o fee tier certos; nos outros protocolos "
        "abre a página de pools da DEX p/ você buscar pelo endereço do "
        "token (célula vazia = sem link confiável). **Fonte dos dados** "
        "abre a pool na DefiLlama. Antes de conectar a carteira ou "
        "assinar, confira rede, par, fee tier e endereço — link é "
        "conveniência, não recomendação.")
    _render_save_favorite(data, enriched, "correlacionadas", "opp_corr")


def _tab_opp_stocks(data):
    st.caption(
        "Pools de ações e ETFs tokenizados pareados com cripto/stable "
        "— camada de diversificação: o preço anda com a bolsa "
        "americana, não com o humor do mercado cripto. Na Robinhood "
        "Chain são os Stock Tokens (pares com USDG/WETH); na Solana, "
        "os xStocks da Backed (SPYx, MSTRx..., pares com USDC/SOL). "
        "SPY/QQQ/GLD são a parte defensiva; MSTR é alavancada em BTC "
        "na prática e não diversifica contra cripto.")
    st.warning(
        "⚠️ **Token de ação não é a ação**: é um certificado/título "
        "do emissor (sem voto e sem ser sócio) — além do risco da "
        "bolsa, existe o risco do emissor e restrições por país. A "
        "bolsa fecha no fim de semana/feriado, mas a pool negocia "
        "24/7: pode abrir gap na segunda e o preço do token pode "
        "desviar da ação real (prêmio/desconto). Liquidez é menor "
        "que a de cripto grande e APR aqui é foto de 24h anualizada, "
        "sem descontar IL. A lista é de tickers conhecidos e só "
        "ficam pools do contrato com maior liquidez, mas **nome "
        "igual não garante ser o token oficial** — confira "
        "emissor e contrato antes de qualquer entrada.")
    c1, c2, c3, c4 = st.columns(4)
    network_label = c1.selectbox("Rede", list(STOCK_NETWORKS),
                                 key="stk_network")
    aporte_brl = c2.number_input("Seu aporte planejado (R$)",
                                 min_value=0.0, step=10.0,
                                 key="stk_aporte_brl")
    min_tvl = c3.number_input("Liquidez mínima (US$)", min_value=0.0,
                              step=5000.0, key="stk_min_tvl")
    sort_by = c4.selectbox(
        "Ordenar por",
        ["Fees/dia p/ seu aporte", "APR bruto", "Volume 24h",
         "Liquidez/TVL"],
        key="stk_sort")
    tickers = st.multiselect(
        "Ações/ETFs da lista (cada um é uma consulta à API gratuita; "
        "cache de 10 min)",
        list(STOCK_TOKENS), key="stk_tickers",
        format_func=lambda t: f"{t} — {STOCK_TOKENS[t][0]}")
    if st.button("🔄 Atualizar tokens de ações (cache de 10 min)"):
        _cached_fetch_stocks.clear()
    if not tickers:
        st.info("Selecione pelo menos uma ação/ETF da lista.")
        return

    slug = STOCK_NETWORKS[network_label]
    try:
        with st.spinner("Consultando o GeckoTerminal..."):
            rows, failed = _cached_fetch_stocks(slug, tuple(tickers))
    except Exception as exc:
        st.error(str(exc))
        st.markdown("Consulta manual: "
                    f"[geckoterminal.com/{slug}/pools]"
                    f"(https://www.geckoterminal.com/{slug}/pools) "
                    "— busque pelo ticker (ex.: SPY ou SPYx).")
        return
    if failed:
        st.warning("Não consegui consultar agora: "
                   + "; ".join(failed)
                   + ". A API gratuita limita as consultas por "
                     "minuto — o resultado abaixo é parcial; "
                     "atualize de novo em alguns minutos.")

    usd_brl = (data.get("settings") or {}).get("usd_brl") \
        or DEFAULT_USD_BRL
    enriched = [{**r, **stock_metrics(r, aporte_brl, usd_brl)}
                for r in rows if (r["tvl_usd"] or 0) >= min_tvl]
    sort_keys = {"Fees/dia p/ seu aporte": "fees_day_brl",
                 "APR bruto": "fee_apr_pct",
                 "Volume 24h": "volume_24h_usd",
                 "Liquidez/TVL": "tvl_usd"}
    key = sort_keys[sort_by]
    enriched.sort(key=lambda r: (r.get(key) is not None,
                                 r.get(key) or 0), reverse=True)
    if not enriched:
        st.info("Nenhuma pool de token de ação passou nos filtros "
                "nessa rede (GLD, por exemplo, não apareceu na "
                "Robinhood Chain na leitura de 2026-12-16). Tente "
                "outra rede, mais tickers ou liquidez mínima menor.")
        return

    def _brl_day(v):
        return f"R$ {v:,.4f}" if v is not None else "—"

    display = [{
        "Faixa de risco": r["risco_acao"],
        "Ação/ETF": f"{r['ticker']} — {r['stock_name']}",
        "Token": r["token_symbol"],
        "Par": r["pool"],
        "Rede": r["network_label"],
        "DEX": r["dex"] + (" · fee dinâmica"
                           if is_dynamic_fee_dex(r["dex"]) else ""),
        "Fee tier": (fmt_pct(r["fee_pct"], 3)
                     + (" dinâmica (teto)"
                        if is_dynamic_fee_dex(r["dex"]) else ""))
                    if r["fee_pct"] is not None else "não informado/?",
        "Liquidez/TVL": fmt_usd(r["tvl_usd"]),
        "Volume 24h": fmt_usd(r["volume_24h_usd"]),
        "Variação 24h": fmt_pct(r["change_24h_pct"]),
        "APR bruto (24h)": fmt_ceiling(fmt_big_pct(r["fee_apr_pct"]), r),
        "Fees/dia p/ seu aporte": fmt_ceiling(
            _brl_day(r["fees_day_brl"]), r),
        "% da pool seria sua": fmt_pct(r["share_pct"], 4),
        "Adicionar liquidez": r.get("dex_link"),
        "Fonte dos dados": r.get("source_link"),
    } for r in enriched]
    if pd is not None:
        st.dataframe(
            pd.DataFrame(display), width="stretch", hide_index=True,
            column_config={
                "Adicionar liquidez": st.column_config.LinkColumn(
                    "Adicionar liquidez", display_text="Abrir pool ↗"),
                "Fonte dos dados": st.column_config.LinkColumn(
                    "Fonte dos dados", display_text="Ver fonte ↗"),
            })
    else:
        st.table(display)
    st.caption(
        "Como ler: **APR bruto** = volume 24h × fee × 365 ÷ TVL, só "
        "quando o fee tier aparece no nome da pool (na Solana a "
        "Raydium não mostra a taxa no nome, então APR/fees ficam "
        "como desconhecidos — confira na DEX). **≤ = teto teórico** "
        "nas linhas de **fee dinâmica** (Ramses, Aero Slipstream): "
        "a fee real oscila abaixo da tier, pode haver split das "
        "fees com o protocolo e recompensas separadas, sem "
        "percentual fixo descontado aqui — confira o número real "
        "na tela da DEX antes de entrar. **Fees/dia p/ seu "
        "aporte** já desconta a diluição do seu dinheiro: fees24h × "
        "aporte ÷ (TVL + aporte), convertido pelo câmbio do painel; "
        "supõe manter o volume de 24h e ficar dentro da faixa, "
        "antes de IL e custos. O selo é a faixa de risco do ativo "
        "por trás (🟢 ETF amplo/ouro, 🟡 blue chip, 🟠 volátil), "
        "não uma nota da pool. **Adicionar liquidez** abre a pool "
        "na DEX a partir do endereço da API (célula vazia = sem "
        "link direto confiável); **Fonte dos dados** abre a pool "
        "no GeckoTerminal. Antes de conectar a carteira ou "
        "assinar, confira rede, par, fee tier, endereço da pool e "
        "o contrato/emissor do token de ação — cópia com o mesmo "
        "ticker existe. Fonte: API pública do GeckoTerminal "
        "(busca por ticker da lista branca).")
    _render_save_favorite(data, enriched, "acoes", "opp_stocks")



def tab_opportunities(data):
    st.subheader("🔎 Oportunidades de pools por faixa de risco")
    _opp_defaults()
    preset_name = st.selectbox(
        "Preset de risco (ajusta os filtros das camadas Base/Degen)",
        list(RISK_PRESETS), key="risk_preset",
        on_change=_apply_risk_preset)
    st.caption(RISK_PRESETS[preset_name]["desc"]
               + " Escada de metas: R$ 1 → 2 → 3 → 5 → 10/dia, "
                 "diversificando entre as camadas em vez de apostar tudo "
                 "numa pool só.")
    sub_base, sub_corr, sub_stocks, sub_degen = st.tabs(
        ["🟢 Base (DefiLlama)", "🔵 Pares Correlacionados (DefiLlama)",
         "📈 Tokens de Ações (ações tokenizadas)",
         "🔴 Radar Degen (GeckoTerminal)"])
    with sub_base:
        _tab_opp_base(data)
    with sub_corr:
        _tab_opp_correlated(data)
    with sub_stocks:
        _tab_opp_stocks(data)
    with sub_degen:
        _tab_opp_degen(data)


def tab_simulator(data):
    st.subheader("🧮 Simulador de faixa (CLMM)")
    st.caption("Compara faixas para o mesmo capital e preço: índice de coleta "
               "relativo à primeira faixa (100 = referência), composição dos "
               "tokens e distância até sair da faixa.")
    active = [p for p in data["positions"] if p.get("active", True)
              and p.get("range_min") and p.get("range_max")]
    default_capital = 40.69
    default_price = 1478.94
    defaults = [("Atual", 1446.7, 1939.19), ("1300–1939", 1300, 1939.19),
                ("1200–1939", 1200, 1939.19), ("1300–1800", 1300, 1800),
                ("1300–1700", 1300, 1700)]
    if active:
        pos = active[0]
        default_capital = position_patrimony(pos) or default_capital
        default_price = pos.get("current_price") or default_price
        defaults[0] = ("Atual", pos["range_min"], pos["range_max"])

    c1, c2 = st.columns(2)
    capital = c1.number_input("Capital (US$)", min_value=0.01, step=10.0,
                              value=float(default_capital))
    price = c2.number_input("Preço atual", min_value=0.01, step=1.0,
                            value=float(default_price))
    text = st.text_area(
        "Faixas candidatas (uma por linha: nome;mínimo;máximo)",
        value="\n".join(f"{n};{lo};{hi}" for n, lo, hi in defaults), height=140)

    candidates = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(";")]
        if len(parts) != 3:
            continue
        try:
            candidates.append((parts[0], float(parts[1]), float(parts[2])))
        except ValueError:
            continue
    if not candidates:
        st.warning("Informe ao menos uma faixa válida no formato nome;mínimo;máximo.")
        return

    rows, base_liquidity = [], None
    for name, lo, hi in candidates:
        metrics = clmm_range_metrics(capital, price, lo, hi)
        if metrics is None:
            continue
        if base_liquidity is None:
            base_liquidity = metrics["liquidity"]
        rows.append({
            "Faixa": name, "Mínimo": f"{lo:,.2f}", "Máximo": f"{hi:,.2f}",
            "Índice de coleta": round(metrics["liquidity"] / base_liquidity * 100.0, 1),
            "% volátil": fmt_pct(metrics["volatile_pct"]),
            "% estável": fmt_pct(metrics["stable_pct"]),
            "Aguenta queda": fmt_pct(metrics["downside_pct"]),
            "Aguenta alta": fmt_pct(metrics["upside_pct"]),
            "Na faixa?": "✅" if metrics["in_range"] else "❌",
        })
    if pd is not None and rows:
        df = pd.DataFrame(rows)
        st.dataframe(df, width="stretch", hide_index=True)
        st.bar_chart(df.set_index("Faixa")["Índice de coleta"])
    else:
        st.table(rows)
    st.caption("Índice maior = fatia maior das taxas enquanto estiver dentro da "
               "faixa, assumindo mesma liquidez ativa da pool. Faixa mais larga "
               "coleta menos por dia, mas fica mais tempo dentro do range. "
               "Rebalancear exige fechar, ajustar tokens e reabrir (swap + gas).")



# ----------------------------------------------------------------------
# Abas Guia de Análise, Favoritas e Plataformas
# ----------------------------------------------------------------------

def _favorite_label(fav):
    parts = [fav.get("pair") or "pool sem nome"]
    meta = " · ".join(str(x) for x in (
        fav.get("network"), fav.get("dex"), fav.get("fee_tier")) if x)
    if meta:
        parts.append(meta)
    parts.append(fav.get("status") or "estudando")
    return " — ".join(parts)


def _render_save_favorite(data, rows, source, key_prefix):
    """Seletor + botão p/ salvar uma pool exibida nos favoritos."""
    if not rows:
        return
    st.markdown("**⭐ Guardar uma pool desta tabela para estudar**")
    labels = []
    for row in rows:
        fav = favorite_from_opportunity(row, source)
        labels.append(_favorite_label(fav))
    c1, c2 = st.columns([3, 1])
    idx = c1.selectbox(
        "Pool exibida na tabela", range(len(rows)),
        format_func=lambda i: f"{i + 1}. {labels[i]}",
        key=f"{key_prefix}_fav_idx_{len(rows)}")
    if c2.button("⭐ Salvar nos favoritos", key=f"{key_prefix}_fav_btn"):
        fav, created = add_favorite(
            data, favorite_from_opportunity(rows[idx], source))
        if created:
            save_data(data)
            st.success(f"⭐ {fav['pair']} salva na aba Favoritas "
                       f"({FAVORITE_SOURCES[source]}). Abra a aba "
                       "⭐ Favoritas e siga o checklist do Guia.")
        else:
            st.warning(f"{fav['pair']} já está nos favoritos — não "
                       "criei cópia. O estudo dela continua na aba "
                       "⭐ Favoritas.")


def tab_favorites(data):
    st.subheader("⭐ Pools favoritas para estudar")
    st.caption("Versão 27/12 · ciclo 4+1 no topo + barras de coletas por pool + Base DefiLlama/Guia/Favoritas/Plataformas/Tokens de Ações. "
               "Guarde aqui as pools que você quer estudar com calma "
               "— salvas da aba Oportunidades ou cadastradas à mão — "
               "com links, status, notas e o progresso do checklist "
               "do Guia. Fica salvo nos seus dados, entre sessões.")
    flash = st.session_state.pop("favorites_flash", None)
    if flash:
        st.success(flash)

    with st.expander("➕ Cadastrar pool manualmente"):
        with st.form("favorite_manual_form"):
            c1, c2, c3 = st.columns(3)
            pair = c1.text_input("Par / nome da pool *",
                                 placeholder="Ex.: CHUMP/WETH")
            network = c2.selectbox("Rede", NETWORKS)
            dex = c3.text_input("DEX / protocolo",
                                placeholder="Ex.: Uniswap V3")
            c1, c2, c3 = st.columns(3)
            fee_tier = c1.text_input("Fee tier", placeholder="Ex.: 0.3%")
            status = c2.selectbox("Status", FAVORITE_STATUSES)
            saved_note = c3.text_input(
                "De onde você achou (opcional)",
                placeholder="Ex.: DexScreener, print do grupo...")
            pool_link = st.text_input(
                "Link da pool na DEX (Abrir pool)",
                placeholder="https://...")
            source_link = st.text_input(
                "Link da fonte/gráfico (DexScreener, GeckoTerminal...)",
                placeholder="https://...")
            c1, c2 = st.columns(2)
            pool_address = c1.text_input("Endereço da pool (opcional)")
            token_contract = c2.text_input(
                "Contrato do token (opcional)")
            notes = st.text_area("Notas do estudo", height=80)
            if st.form_submit_button("⭐ Salvar favorita"):
                if not pair.strip():
                    st.error("Informe pelo menos o par/nome da pool.")
                else:
                    invalid = [name for name, url in (
                        ("link da pool", pool_link),
                        ("link da fonte", source_link))
                        if url.strip() and not _clean_url(url)]
                    full_notes = notes.strip()
                    if saved_note.strip():
                        full_notes = (f"Achada via: {saved_note.strip()}. "
                                      + full_notes).strip()
                    fav, created = add_favorite(data, {
                        "pair": pair, "network": network, "dex": dex,
                        "fee_tier": fee_tier, "status": status,
                        "pool_link": pool_link,
                        "source_link": source_link,
                        "pool_address": pool_address,
                        "token_contract": token_contract,
                        "notes": full_notes, "source": "manual",
                    })
                    if created:
                        save_data(data)
                        msg = f"⭐ {fav['pair']} salva nos favoritos."
                        if invalid:
                            msg += (" Atenção: " + " e ".join(invalid)
                                    + " não parecia link http/https e "
                                      "não foi guardado.")
                        st.session_state["favorites_flash"] = msg
                        st.rerun()
                    else:
                        st.warning(f"{fav['pair']} já está nos "
                                   "favoritos — não criei cópia.")

    favorites = data.get("favorites", []) or []
    if not favorites:
        st.info("Nenhuma favorita ainda. Dois caminhos: na aba "
                "**🔎 Oportunidades**, embaixo de cada tabela "
                "(Base, Pares Correlacionados e Radar Degen), "
                "escolha a pool e clique em **⭐ Salvar nos "
                "favoritos**; ou cadastre à mão no formulário acima, "
                "colando os links que você achou no DexScreener ou "
                "em outra plataforma.")
        return

    st.markdown(f"**{len(favorites)} pool(s) guardada(s)** — o "
                "checklist de cada uma fica na aba 🧭 Guia de Análise.")
    for fav in favorites:
        verdict = checklist_verdict(
            (fav.get("checklist") or {}).get("done"),
            (fav.get("checklist") or {}).get("alerts"))
        with st.container(border=True):
            st.markdown(f"### ⭐ {html.escape(fav['pair'] or 'pool')}")
            meta = " · ".join(str(x) for x in (
                fav.get("network"), fav.get("dex"),
                fav.get("fee_tier")) if x)
            origin = FAVORITE_SOURCES.get(fav.get("source"), "manual")
            saved = fav.get("saved_at") or "—"
            st.caption(f"{meta} · status: **{fav['status']}** · "
                       f"salva em {saved} · origem: {origin}")
            st.caption(f"Checklist do Guia: {verdict['done']}/"
                       f"{verdict['total']} etapas · "
                       f"{verdict['alerts']} alerta(s) crítico(s) — "
                       f"{verdict['label']}")
            link_cols = st.columns(2)
            if fav.get("pool_link"):
                link_cols[0].link_button("Abrir pool ↗",
                                         fav["pool_link"])
            if fav.get("source_link"):
                link_cols[1].link_button("Ver fonte/gráfico ↗",
                                         fav["source_link"])
            if fav.get("pool_address"):
                st.caption(f"Endereço da pool: `{fav['pool_address']}`")
            if fav.get("token_contract"):
                st.caption("Contrato do token: "
                           f"`{fav['token_contract']}`")
            fid = fav["id"]
            c1, c2 = st.columns([1, 2])
            new_status = c1.selectbox(
                "Status", FAVORITE_STATUSES,
                index=FAVORITE_STATUSES.index(fav["status"])
                if fav["status"] in FAVORITE_STATUSES else 0,
                key=f"fav_status_{fid}")
            new_notes = c2.text_area(
                "Notas", value=fav.get("notes") or "", height=80,
                key=f"fav_notes_{fid}")
            c1, c2, c3 = st.columns(3)
            if c1.button("💾 Salvar status/notas",
                         key=f"fav_save_{fid}"):
                fav["status"] = new_status
                fav["notes"] = new_notes
                fav["updated_at"] = date.today().isoformat()
                save_data(data)
                st.session_state["favorites_flash"] = (
                    f"💾 {fav['pair']}: status/notas salvos.")
                st.rerun()
            confirm = c2.checkbox("Confirmo excluir",
                                  key=f"fav_del_confirm_{fid}")
            if c3.button("🗑️ Excluir favorita", key=f"fav_del_{fid}"):
                if not confirm:
                    st.warning("Marque **Confirmo excluir** antes de "
                               "excluir — assim não apaga sem querer.")
                else:
                    data["favorites"] = [
                        f for f in favorites if f.get("id") != fid]
                    save_data(data)
                    st.session_state["favorites_flash"] = (
                        f"🗑️ {fav['pair']} removida dos favoritos.")
                    st.rerun()


def tab_guide(data):
    st.subheader("🧭 Guia de Análise — sequência para avaliar uma pool")
    st.caption("Versão 27/12 · ciclo 4+1 no topo + barras de coletas por pool + Base DefiLlama/Guia/Favoritas/Plataformas/Tokens de Ações. "
               "É o mesmo processo usado na CHUMP, agora dentro do "
               "painel: siga as etapas na ordem, sem pular a de "
               "contrato. APR bonito não aprova pool nenhuma sozinho.")
    boxes = []
    for i, step in enumerate(GUIDE_STEPS, start=1):
        boxes.append(
            "<div style='background:#1e2129;border:1px solid #2f6f4e;"
            "border-radius:12px;padding:10px 12px;min-width:118px;"
            "flex:1 1 118px;text-align:center'>"
            f"<div style='font-size:1.25rem'>{step['icon']}</div>"
            f"<div style='font-weight:800;color:#ffd166'>{i}</div>"
            "<div style='font-size:0.85rem;font-weight:700;"
            f"color:#fafafa'>{html.escape(step['short'])}</div></div>")
        if i < len(GUIDE_STEPS):
            boxes.append(
                "<div style='align-self:center;color:#3ddc84;"
                "font-weight:800'>➜</div>")
    st.markdown(
        "<div style='display:flex;flex-wrap:wrap;gap:6px;"
        "align-items:stretch;margin:8px 0 4px'>"
        + "".join(boxes) + "</div>", unsafe_allow_html=True)
    st.caption("Achou a pool → conferiu identidade, gráfico, "
               "atividade e contrato → traduziu o APR para o seu "
               "aporte → definiu faixa, rota, tamanho e gatilhos → "
               "registrou e monitora. Qualquer alerta crítico no "
               "caminho reprova a entrada.")

    st.markdown("### As 10 etapas, uma por uma")
    for i, step in enumerate(GUIDE_STEPS, start=1):
        with st.expander(f"{i}. {step['icon']} {step['title']}"):
            st.markdown(f"**Onde olhar:** {step['where']}")
            st.markdown(f"**O que fazer:** {step['do']}")
            st.markdown(f"✅ **Passa se:** {step['ok']}")
            st.markdown(f"🚨 **Sinal de alerta:** {step['alert']}")

    st.markdown("### Exemplos reais seus")
    with st.expander("✅ CHUMP/WETH — passou no teste pequeno "
                     "(e saiu sem perseguir o topo)"):
        st.markdown(
            "Na foto da análise: liquidez de ~US$ 161 mil e volume "
            "24h de ~US$ 221 mil (volume alto em relação ao "
            "tamanho da pool, etapa 3), mas **996 transações com "
            "só 142 traders únicos** — sinal de atenção a "
            "concentração/bot, então o teste foi pequeno e com "
            "coleta frequente. Contrato triado sem "
            "pausa/mint/blacklist/honeypot e dono renunciado "
            "(etapa 4). Faixa ampla de **-50%/+100%** para aguentar "
            "a volatilidade (etapa 6) e fees estimadas para o "
            "aporte real de ~R$ 100, não para o APR de vitrine "
            "(etapa 5). Quando rompeu a faixa por cima, você "
            "coletou, encerrou com lucro e deixou a CHUMP só no "
            "radar para reentrada em recuo — sem reabrir comprando "
            "no topo (etapa 9). Rendimento passado não é promessa: "
            "o que o exemplo ensina é o processo.")
    with st.expander("⛔ BONER — reprovada pelo risco de contrato"):
        st.markdown(
            "A pool chamava atenção pelo APR, mas o contrato tinha "
            "possibilidade de **pausar/bloquear transferências** "
            "(etapa 4). Se o token pode ser travado, a liquidez de "
            "saída pode virar zero e as fees não compensam. "
            "Decisão: não entrar, mesmo com número bonito na tela. "
            "É exatamente o alerta crítico do checklist abaixo.")

    st.markdown("### 📈 Extra: se for token de ação/ETF")
    st.markdown(
        "Além das 10 etapas, confira três coisas: **(1) emissor e "
        "contrato** — token de ação é certificado do emissor, não "
        "a ação (sem voto); confirme que o contrato é o oficial "
        "dele, porque cópia com o mesmo ticker existe. **(2) "
        "Prêmio/desconto** — compare o preço do token com o da "
        "ação/ETF real; pagar prêmio é começar atrás. **(3) "
        "Horário da bolsa** — a bolsa fecha no fim de semana e em "
        "feriado, mas a pool negocia 24/7: faixa apertada pode "
        "acordar fora do range na segunda. E lembre: MSTR anda "
        "colada no BTC (não é diversificação defensiva); SPY/QQQ/"
        "GLD são a camada que diversifica de verdade.")

    st.markdown("### ✅ Checklist da análise")
    favorites = data.get("favorites", []) or []
    options = ["__avulsa__"] + [f["id"] for f in favorites]
    labels = {"__avulsa__": "Análise avulsa (não salva numa favorita)"}
    labels.update({f["id"]: _favorite_label(f) for f in favorites})
    target = st.selectbox(
        "Qual pool você está analisando?", options,
        format_func=lambda value: labels[value], key="guide_target")
    if not favorites:
        st.caption("Dica: salve a pool na aba ⭐ Favoritas (ou pela "
                   "aba Oportunidades) para o progresso do checklist "
                   "ficar guardado e você retomar o estudo depois.")
    fav = next((f for f in favorites if f["id"] == target), None)
    if st.session_state.get("guide_loaded_target") != target:
        if fav is not None:
            saved = fav.get("checklist") or {}
            done_saved = saved.get("done") or []
            alerts_saved = saved.get("alerts") or []
            st.session_state["guide_status"] = fav.get("status")
        else:
            avulsa = st.session_state.get("guide_avulsa") or {}
            done_saved = avulsa.get("done") or []
            alerts_saved = avulsa.get("alerts") or []
        for step_id in GUIDE_STEP_IDS:
            st.session_state[f"guide_done_{step_id}"] = \
                step_id in done_saved
        for alert_id in GUIDE_ALERT_IDS:
            st.session_state[f"guide_alert_{alert_id}"] = \
                alert_id in alerts_saved
        st.session_state["guide_loaded_target"] = target

    st.markdown("**Etapas concluídas** (marque só o que você "
                "realmente conferiu):")
    done = []
    for i, step in enumerate(GUIDE_STEPS, start=1):
        if st.checkbox(f"{i}. {step['icon']} {step['title']}",
                       key=f"guide_done_{step['id']}"):
            done.append(step["id"])
    st.markdown("**🚨 Sinais de alerta críticos** (qualquer um "
                "marcado = não entrar):")
    alerts = []
    for alert_id, label in GUIDE_CRITICAL_ALERTS:
        if st.checkbox(label, key=f"guide_alert_{alert_id}"):
            alerts.append(alert_id)

    verdict = checklist_verdict(done, alerts)
    st.progress(verdict["done"] / verdict["total"] if verdict["total"]
                else 0.0,
                text=f"{verdict['done']} de {verdict['total']} etapas")
    if verdict["code"] == "blocked":
        st.error(verdict["label"])
    elif verdict["code"] == "ready":
        st.success(verdict["label"])
    else:
        st.info(verdict["label"])

    if fav is not None:
        saved = fav.get("checklist") or {}
        if (sorted(saved.get("done") or []) != sorted(done)
                or sorted(saved.get("alerts") or []) != sorted(alerts)):
            update_favorite_checklist(data, fav["id"], done, alerts)
            save_data(data)
            st.caption("💾 Progresso e alertas salvos automaticamente "
                       "nesta favorita.")
        c1, c2 = st.columns([2, 1])
        status = c1.selectbox(
            "Status desta favorita", FAVORITE_STATUSES,
            index=FAVORITE_STATUSES.index(fav["status"])
            if fav["status"] in FAVORITE_STATUSES else 0,
            key=f"guide_status_select_{target}")
        if c2.button("💾 Salvar status", key="guide_status_btn"):
            update_favorite_checklist(data, fav["id"], done, alerts,
                                      status=status)
            st.session_state["guide_status"] = status
            save_data(data)
            st.success(f"Status de {fav['pair']} salvo: {status}.")
    else:
        st.session_state["guide_avulsa"] = {"done": done,
                                            "alerts": alerts}
        st.caption("Análise avulsa: o progresso fica só nesta sessão "
                   "do painel. Para guardar, salve a pool na aba "
                   "⭐ Favoritas e selecione ela aqui.")


def tab_platforms(data=None):
    st.subheader("🧰 Plataformas — onde olhar cada coisa")
    st.caption("Versão 27/12 · ciclo 4+1 no topo + barras de coletas por pool + Base DefiLlama/Guia/Favoritas/Plataformas/Tokens de Ações. "
               "Cada plataforma responde uma pergunta do fluxo de "
               "análise. Use as de análise só para leitura, sem "
               "conectar carteira em página não verificada; "
               "conectar, só na DEX oficial conferida, na hora de "
               "executar. APR de vitrine não é promessa de "
               "rendimento.")
    for group, platforms in PLATFORMS:
        st.markdown(f"### {group}")
        for platform in platforms:
            with st.container(border=True):
                st.markdown(f"#### {html.escape(platform['name'])}")
                st.caption(f"Entra em: {platform['step']}")
                st.markdown(f"**Para que serve:** {platform['serve']}")
                st.markdown(f"**O que olhar:** {platform['look']}")
                st.markdown(f"**Cuidado / o que ela não prova:** "
                            f"{platform['care']}")
                st.link_button(f"Abrir {platform['name']} ↗",
                               platform["url"])


def main():
    st.set_page_config(page_title="DeFi Liquidity Manager", layout="wide",
                       initial_sidebar_state="collapsed")
    st.markdown("""
    <style>
        :root { color-scheme: dark; }
        .stApp { background-color: #0e1117; color: #fafafa; }
        .block-container { padding-top: 2.5rem; }
        .stApp h1, .stApp h2, .stApp h3, .stApp h4,
        .stApp p, .stApp li, .stApp label,
        .stApp [data-testid="stMarkdownContainer"],
        .stApp [data-testid="stCaptionContainer"] { color: #fafafa; }
        .stApp [data-testid="stCaptionContainer"] { color: #b8bcc4; }
        .stApp [data-baseweb="tab"] { color: #c9ccd4; }
        .stApp [aria-selected="true"][data-baseweb="tab"] { color: #ffffff; }
        div[data-testid="stMetric"] {
            background-color: #1e2129; padding: 15px; border-radius: 10px;
            box-shadow: 0 4px 6px rgba(0, 0, 0, 0.3);
        }
        div[data-testid="stMetric"] label { color: #a0a0a0; }
        div[data-testid="stMetricValue"] { color: #ffffff; }
        .stButton>button { width: 100%; border-radius: 8px; }
        .stApp .stButton>button, .stApp [data-testid="stFormSubmitButton"]>button {
            background-color: #f0f2f6; color: #111318; border: 1px solid #4a4f5a;
        }
        .stApp .stButton>button p, .stApp [data-testid="stFormSubmitButton"]>button p { color: #111318; }
        div[data-testid="stMetricDelta"] { color: #0a5c2e !important; background-color: #d7f0e0 !important; }
        div[data-testid="stMetricDelta"] * { color: #0a5c2e !important; }
        div[data-testid="stMetricDelta"] svg { fill: #0a5c2e !important; }
        .stApp input, .stApp textarea { color: #fafafa !important; }
        .stApp [data-baseweb="select"] *, .stApp [data-baseweb="input"] *,
        .stApp [data-testid="stSelectbox"] *, .stApp [data-testid="stNumberInput"] *,
        .stApp [data-testid="stTextInput"] *, .stApp [data-testid="stDateInput"] * { color: #fafafa !important; }
        .stApp [data-baseweb="select"] > div, .stApp [data-baseweb="input"] {
            background-color: #262a33 !important; }
    </style>
    """, unsafe_allow_html=True)

    if not _check_password():
        return

    try:
        data = load_data()
    except Exception as exc:
        st.error(f"Erro ao carregar os dados ({storage_label()}): {exc} "
                 "Nada foi sobrescrito.")
        return

    # Cabeçalho enxuto em cima e, logo abaixo, os dois cards de
    # incentivo lado a lado: ciclo 4+1 à esquerda e meta dos
    # R$ 100 mil à direita. Ficam acima das abas, visíveis em todas
    # elas; no celular as colunas do Streamlit empilham.
    st.title("💧 DeFi Liquidity Manager")
    st.markdown("🎯 **Escada de taxas:** R$ 1 → 2 → 3 → 5 → 10/dia, "
                "coletando e reinvestindo.")
    st.caption("Versão 27/12 · ciclo 4+1 no topo · barras de coletas · "
               "Base DefiLlama · Guia · Favoritas · Plataformas · "
               f"Tokens de Ações · dados em {storage_label()} · "
               "nunca informe seed phrase/chave privada aqui.")
    head_left, head_right = st.columns([1.0, 1.0],
                                       vertical_alignment="top")
    with head_left:
        _render_strategy_header_card(data)
    with head_right:
        _render_goal_header_card(data)
    (tab1, tab2, tab3, tab4, tab5, tab6, tab7, tab8) = st.tabs([
        "🎯 Meta & Coletas", "📊 Posições", "🧾 Movimentações",
        "🔎 Oportunidades", "🧮 Simulador de Faixa",
        "🧭 Guia de Análise", "⭐ Favoritas", "🧰 Plataformas"])
    with tab1:
        tab_meta(data)
    with tab2:
        tab_positions(data)
    with tab3:
        tab_movements(data)
    with tab4:
        tab_opportunities(data)
    with tab5:
        tab_simulator(data)
    with tab6:
        tab_guide(data)
    with tab7:
        tab_favorites(data)
    with tab8:
        tab_platforms(data)


if __name__ == "__main__" and st is not None:
    main()
