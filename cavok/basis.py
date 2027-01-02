"""How a thing is told depends on what it rests on: 観測 (observed), 実況 (analysed) or 予想 (forecast).

The kind of every chart and report is decided here and handed to the AIs, so that they do not have to guess it.
"""
import re

OBSERVED, ANALYSED, FORECAST = '観測', '実況', '予想'
FACTS = {'METAR': OBSERVED, '航空機からの報告': OBSERVED, 'TAF': FORECAST, 'TAF判定': FORECAST, '上空の予報': FORECAST, '地点の数値予報': FORECAST,
         '空港の下層の計算': FORECAST, '上空の気圧配置の計算': FORECAST, '悪天予想図と経路': FORECAST, '地上天気図の解析': 'chartsはforecastがfalseなら実況、trueなら予想。changesは予想',
         '衛星・レーダーと経路': 'whenに「実況」とあるものは観測、「1時間後の予想」は予想', '滞空地点の解析': '今のレーダーと衛星画像は観測、予想図と数値予報は予想'}
MIXED = {'chart:discussion': '実況と予想の両方。本文の書き方で見分ける'}
ANALYSED_CHARTS = ('chart:surface-now', 'chart:upper-300', 'chart:upper-850')
OBSERVED_CHARTS = re.compile(r'chart:(?:spot-.+-)?(?:satellite|radar)(?:-\d+)?')

RULES = """説明の言い方は、根拠の種類（観測・実況・予想）で変える。どの種類の、いつの話かが分かるように言い、1つの文に違う種類を混ぜない。
  観測（METAR、航空機からの報告、レーダー、衛星画像、OBSとあるSIGMET）: 観測した時刻と場所を添えて、観測の結果だけを、「〜を観測しました」「〜の観測では、〜でした」と述べる。推定（原因、写っていないものの推測、可能性、これからの動き、飛行への影響）を入れない。その時刻と場所の事実なので、ほかの場所や飛行時刻もそうだと言わない。
  実況（実況の地上天気図と高層天気図）: 解析された結果の事実だけを、「〜があります」「〜を解析しました」と述べる。図にある移動の向きと速さは「〜へ進んでいます」と述べてよい。実況図の説明には、原因、仕組み、一般的な性質、飛行への影響、可能性、見通しを入れない。
  予想（予想図、TAF、数値予報、降水ナウキャスト、FCSTとあるSIGMET）: 対象の時刻を添えて、見込みであることを「〜となる見込みです」「〜が続く見込みです」と述べる。「〜があります」「〜になります」のように、起きている事実や決まった事として言わない。
  推定、原因、飛行への影響が要るときは、観測と実況の事実とは別の文で、推定や見込みと分かるように述べる。
  「」の中は言い方の例である。語尾は、種類の区別を保ったまま、内容に合わせて自然な形に変える（「雪が続く見込みです」「視程は3,000mでした」「高気圧があり、東へ進んでいます」）。同じ語尾を不自然に繰り返さない。"""


def of_chart(cid):
    """The kind of a chart, or of a close-up of one (chart:upper-300/1)."""
    cid = cid.split('/')[0]
    return MIXED.get(cid) or (ANALYSED if cid in ANALYSED_CHARTS else OBSERVED if OBSERVED_CHARTS.fullmatch(cid) else FORECAST)


def of_fact(fact):
    """The kind of a collected fact, or None for what is no weather of this flight, such as a NOTAM."""
    if fact['type'] == 'SIGMET' and fact.get('raw'):
        return OBSERVED if re.search(r'\bOBS\b', fact['raw']) else FORECAST
    return FACTS.get(fact['type'])


SUPPOSED = re.compile('でしょう|だろう|見込|見通し|可能性|おそれ|恐れ|予想|予測|考えられ|影響し|影響を')


def facts_only(text):
    """What is said of an analysis or an observation without the sentences that suppose or expect something. As it was when nothing else is left."""
    kept = ''.join(s for s in re.split(r'(?<=。)', text) if not SUPPOSED.search(s)).strip()
    return kept or text
