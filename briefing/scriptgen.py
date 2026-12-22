"""Write the narration script for a briefing video.

The AI only chooses wording, order and which facts each scene shows. Camera
targets and data panels come from the collected facts, and every reference and
focus is restricted to an enum built from those facts, so the model cannot
point the video at data that does not exist.
"""
import datetime as dt
import json
import re

import providers

MAX_SCENES = 10
NARRATION_MAX = 260
KINDS = ['overview', 'departure', 'enroute', 'arrival', 'sea', 'notam', 'summary']
SYSTEM = """あなたは航空機乗員・運航支援者向けの気象ブリーフィング原稿を書く補助者です。
入力のJSON（facts）だけを根拠に、日本語の読み上げ原稿を場面ごとに作ります。

厳守事項:
- factsにない数値・現象・予報を作らない。推測や一般論で補わない。
- 欠測・未取得・未接続（available=false）の項目は、その旨をそのまま述べる。「問題なし」と言い換えない。
- SIGMETが0件でも「発表がない」とは断定しない。
- 出発・到着時刻のTAFは、type「TAF判定」のfactの値を使って述べる。自分でTAF原文から計算し直さない。
  at_time（予定時刻。2つあるときは変化の途中でどちらもあり得る）、worst_at_time（予定時刻にかかるTEMPO・PROBも含む最悪）、
  worst_overall（全てのBECMG・FMと、対象のTEMPO・PROBを含む最悪）、temporary_changes（TEMPO・PROB。positionは
  at_time=予定時刻にかかる、before=直前のもの、after=直後のもの）、permanent_changes（TAF内の全てのBECMG・FM）を区別する。
- TEMPO・PROBは「一時的に」と述べ、続く状態のように言わない。カテゴリーnullは「区分不明」と述べる。
- VFR・MVFR・IFR・LIFRは米国の表示区分であり、日本のVMCや最低気象条件を満たすという意味で使わない。
- 運航可否・出発可否の判断はしない。注意点の指摘にとどめる。
- 時刻は日本時間で読む。ICAOコードは空港名と併記してよい。
- 各場面のnarrationは読み上げ用の自然な文で、1場面あたり{max}文字以内。略語は読み上げやすく（例: SIGMET→シグメット）。
- refsにはその場面で画面に出す原文のfact idを入れる。focusは地図の注目先。
- 最初はoverview、最後はsummary。summaryは注意点の要約と、正式な情報で確認するよう促す一文で終える。
- NOTAMと航行警報は未接続である旨を、notamの場面で必ず伝える。""".replace('{max}', str(NARRATION_MAX))


class ScriptError(ValueError):
    pass


def schema(bundle, focus):
    ids = [f['id'] for f in bundle['facts']]
    return {
        'type': 'object',
        'properties': {
            'title': {'type': 'string'},
            'scenes': {'type': 'array', 'items': {
                'type': 'object',
                'properties': {
                    'kind': {'type': 'string', 'enum': KINDS},
                    'title': {'type': 'string'},
                    'narration': {'type': 'string'},
                    'focus': {'type': 'string', 'enum': focus},
                    'refs': {'type': 'array', 'items': {'type': 'string', 'enum': ids}},
                },
                'required': ['kind', 'title', 'narration', 'focus', 'refs'],
                'additionalProperties': False,
            }},
        },
        'required': ['title', 'scenes'],
        'additionalProperties': False,
    }


def prompt_payload(bundle):
    # 'lines' only repeats the judgement as coded text for the slide panel.
    facts = [{k: v for k, v in f.items() if k not in ('coords', 'lines')} for f in bundle['facts']]
    return json.dumps({'flight': {'departure': bundle['airports']['departure'], 'arrival': bundle['airports']['arrival'],
                                  'waypoints': bundle['request']['waypoints'], 'etd': bundle['request'].get('etd'), 'eta': bundle['request'].get('eta'),
                                  'route_distance_nm': bundle['distance_nm']},
                       'facts': facts}, ensure_ascii=False)


def validate(script, bundle, focus):
    ids = {f['id'] for f in bundle['facts']}
    scenes = script.get('scenes')
    if not isinstance(scenes, list) or not 3 <= len(scenes) <= MAX_SCENES:
        raise ScriptError(f'場面数は3〜{MAX_SCENES}にしてください。')
    if scenes[0]['kind'] != 'overview' or scenes[-1]['kind'] != 'summary':
        raise ScriptError('最初はoverview、最後はsummaryにしてください。')
    if not any(s['kind'] == 'notam' for s in scenes):
        raise ScriptError('NOTAM・航行警報が未接続であることを伝える場面がありません。')
    known = {bundle['airports'][r]['icao'] for r in ('departure', 'arrival')}
    for s in scenes:
        if s['focus'] not in focus or not set(s['refs']) <= ids:
            raise ScriptError('存在しないデータを参照しています。')
        if not s['narration'].strip() or len(s['narration']) > NARRATION_MAX * 1.2:
            raise ScriptError('ナレーションの長さが範囲外です。')
        unknown = set(re.findall(r'(?<![A-Z0-9])R[JO][A-Z]{2}(?![A-Z0-9])', s['narration'])) - known
        if unknown:
            raise ScriptError('対象外の空港コードがナレーションにあります: ' + ', '.join(sorted(unknown)))
        s['title'] = s['title'][:40]
    script['title'] = str(script.get('title') or '')[:60]
    return script


def from_ai(provider, bundle, focus, feedback=None):
    user = 'このデータでブリーフィング動画の原稿を作成してください。\n' + prompt_payload(bundle)
    if feedback:
        user += '\n\n前回の原稿に対し、別のAIによる事実確認で次の指摘がありました。factsだけを根拠に修正してください。\n' + json.dumps(feedback, ensure_ascii=False)
    script, model = providers.generate_json(provider, SYSTEM, user, schema(bundle, focus), 'briefing_script')
    return validate(script, bundle, focus), {'provider': provider, 'model': model}


CHECK_SYSTEM = """あなたは航空気象ブリーフィング原稿の事実確認担当です。
facts（収集データ）とscript（読み上げ原稿）を照合し、次の問題だけを指摘してください。
- factsにない数値・現象・時刻・空港・予報を述べている
- factsの値と食い違う（単位・時刻・方角の誤りを含む）
- TAF判定の予定時刻・最悪の値・一時的な変化・BECMGによる変化を取り違えている
- 欠測・未取得・未接続を「問題なし」「発表なし」などと言い換えている
- 運航可否・出発可否を断定している
表現の好みや文体は指摘しない。問題がなければok=trueでissuesは空にする。"""
CHECK_SCHEMA = {
    'type': 'object',
    'properties': {
        'ok': {'type': 'boolean'},
        'issues': {'type': 'array', 'items': {
            'type': 'object',
            'properties': {'scene': {'type': 'integer'}, 'problem': {'type': 'string'}},
            'required': ['scene', 'problem'], 'additionalProperties': False}},
    },
    'required': ['ok', 'issues'],
    'additionalProperties': False,
}


def check(provider, bundle, script):
    user = json.dumps({'facts': json.loads(prompt_payload(bundle))['facts'],
                       'script': [{'scene': i + 1, 'narration': s['narration'], 'refs': s['refs']}
                                  for i, s in enumerate(script['scenes'])]}, ensure_ascii=False)
    result, model = providers.generate_json(provider, CHECK_SYSTEM, user, CHECK_SCHEMA, 'fact_check')
    issues = [i for i in result.get('issues', []) if str(i.get('problem', '')).strip()]
    return {'provider': provider, 'model': model, 'ok': bool(result.get('ok')) and not issues, 'issues': issues[:20]}


HAZARDS = {'TURB': '乱気流', 'ICE': '着氷', 'TS': '雷電', 'TSGR': 'ひょうを伴う雷電', 'VA': '火山灰', 'TC': '熱帯低気圧',
           'MTW': '山岳波', 'DS': '砂じん嵐', 'SS': '砂嵐', 'RDOACT': '放射性物質'}
QUALIFIERS = {'SEV': '強い', 'MOD': '並の', 'EMBD': '埋没した', 'OBSC': '不明瞭な', 'FRQ': '頻繁な', 'ISOL': '散在する', 'OCNL': '時々の', 'SQL': 'スコールラインの'}
WX = {'RA': '雨', 'DZ': '霧雨', 'SN': '雪', 'SG': '霧雪', 'GR': 'ひょう', 'GS': '雪あられ', 'PL': '凍雨', 'BR': 'もや', 'FG': '霧',
      'HZ': '煙霧', 'FU': '煙', 'TS': '雷電', 'SH': 'しゅう雨性の', 'FZ': '着氷性の', 'VC': '付近の', 'BL': '高い地ふぶき', 'DR': '低い地ふぶき',
      'SQ': 'スコール', 'MI': '低い', 'BC': '散在する', 'VA': '火山灰'}


def weather_words(code):
    words = []
    for token in str(code).split():
        intensity = {'-': '弱い', '+': '強い'}.get(token[0], '')
        body = token.lstrip('+-')
        parts = [WX.get(body[i:i + 2]) for i in range(0, len(body), 2)]
        words.append(intensity + ''.join(parts) if all(parts) else token)
    return '、'.join(words)


def visibility(v):
    text = str(v)
    return f"{text[:-1]}マイル以上" if text.endswith('+') else f"{text}マイル"


def spoken_time(iso):
    t = dt.datetime.fromisoformat(iso)
    return f"{t.month}月{t.day}日{t.hour}時{t.minute:02d}分"


def wind(d):
    if 'wspd' not in d:
        return None
    direction = '風向不定' if d.get('wdir') in ('VRB', None) else f"{d['wdir']}度"
    gust = f"、最大{d['wgst']}ノット" if d.get('wgst') else ''
    return f"{direction}の風{d['wspd']}ノット{gust}"


def spoken_condition(state):
    parts = []
    if 'visibility' in state:
        v = state['visibility']
        parts.append(f"視程{v['miles']:g}マイル以上" if v['or_more'] else f"視程{v['metres']}メートル")
    if 'ceiling' in state:
        parts.append('シーリングなし' if state['ceiling']['ft'] is None else f"シーリング{state['ceiling']['ft']}フィート")
    if state.get('weather'):
        parts.append(weather_words(state['weather']))
    if state.get('cb'):
        parts.append('積乱雲')
    if 'wind' in state:
        w = state['wind']
        parts.append(wind({'wdir': w['dir'], 'wspd': w['speed_kt'], 'wgst': w['gust_kt']}))
    if 'wind_shear' in state:
        parts.append('ウインドシアの予報')
    return '、'.join(parts)


def judgement_lines(j, role):
    """Sentences in order of importance; the caller drops the last ones when the scene gets too long."""
    if not j['available']:
        return [j['note']]
    name = lambda c: f'{c}区分' if c else '区分不明'
    plan = f"{'出発' if role == 'departure' else '到着'}予定{j['time_jst']}の予報は"
    now = j['at_time']
    lines = [f"{plan}、{name(now[0]['category'])}、{spoken_condition(now[0])}です。" if len(now) == 1 else
             f"{plan}変化の途中で、{name(now[0]['category'])}から{name(now[-1]['category'])}、{spoken_condition(now[-1])}へ変わります。",
             f"最も悪い場合、予定時刻は{name(j['worst_at_time']['category'])}、前後の変化も含めると{name(j['worst_overall']['category'])}です。"]
    lines += j['limits']
    lines += [f"{t['from']}から{t['to']}は、一時的に{spoken_condition(t['given'])}の予報です。" 
              for t in j['temporary_changes']]
    lines += [f"{c['from']}" + (f"から{c['to']}にかけて" if c['to'] != c['from'] else 'に')
              + f"{name(c['condition']['category'])}、{spoken_condition(c['condition'])}へ変わる予報です。"
              for c in j['permanent_changes'] if c['phase'] == 'after']
    return lines


def spoken_times(text):
    return re.sub(r'(\d{2})/(\d{2}) (\d{2}):(\d{2}) JST', lambda m: f"{int(m[2])}日{int(m[3])}時{m[4]}分", text).replace('〜', 'から')


def airport_lines(bundle, role):
    code = bundle['airports'][role]['icao']
    facts = {f['id']: f for f in bundle['facts']}
    m, t = facts[f'metar:{code}'], facts[f'taf:{code}']
    lines = []
    if m['available']:
        d = m['decoded']
        parts = [p for p in (wind(d), f"視程{visibility(d['visib'])}" if 'visib' in d else None,
                             f"天気は{weather_words(d['wxString'])}" if d.get('wxString') else None,
                             f"飛行区分{d['fltCat']}" if d.get('fltCat') else None) if p]
        lines.append(f"{m['time_jst']}の実況は、" + '、'.join(parts) + '。' if parts else f"{m['time_jst']}の実況があります。原文を確認してください。")
    else:
        lines.append(f"実況は{m['note']}です。")
    j = facts[f'tafjudge:{role}']
    if t['available']:
        lines += judgement_lines(j, role)
    else:
        lines.append(f"飛行場予報は{t['note']}です。")
    lines, more = [spoken_times(line) for line in lines], '以降の変化は画面と原文で確認してください。'
    text = ''.join(lines)
    while len(text) > NARRATION_MAX and len(lines) > 1:
        lines.pop()
        text = ''.join(lines) + more
    return code, text, [m['id'], t['id'], j['id']]


def template(bundle, focus):
    """Deterministic script used when no API key is configured (or for tests)."""
    dep, arr = bundle['airports']['departure'], bundle['airports']['arrival']
    etd, eta = bundle['request'].get('etd'), bundle['request'].get('eta')
    scenes = [{'kind': 'overview', 'title': f"{dep['icao']} → {arr['icao']}", 'focus': 'route', 'refs': [],
               'narration': f"{dep['icao']}から{arr['icao']}まで、経路距離およそ{bundle['distance_nm']}海里の気象ブリーフィングです。"
                            + (f"出発予定は{spoken_time(etd)}です。" if etd else '')
                            + (f"到着予定は{spoken_time(eta)}です。" if eta else '') + 'データは自動収集した参考情報です。'}]
    for role, kind in (('departure', 'departure'), ('arrival', 'arrival')):
        code, text, refs = airport_lines(bundle, role)
        scenes.append({'kind': kind, 'title': f"{'出発' if role == 'departure' else '到着'} {code}", 'focus': f'airport:{role}',
                       'refs': refs, 'narration': text})
        if role == 'departure':
            sig = [f for f in bundle['facts'] if f['type'] == 'SIGMET']
            hits = [f for f in sig if f['available'] and f.get('raw')]
            if hits:
                for f in hits[:3]:
                    rel = {'crosses': '経路にかかる', 'near': '経路付近の', 'no_geometry': '範囲情報のない'}[f['relation']]
                    layer = f"、{f['base_ft']}から{f['top_ft']}フィート" if f.get('base_ft') and f.get('top_ft') else ''
                    scenes.append({'kind': 'enroute', 'title': f"SIGMET {f.get('hazard') or ''}".strip(),
                                   'focus': f['id'] if f['id'] in focus else 'route', 'refs': [f['id']],
                                   'narration': f"{rel}シグメットがあります。{QUALIFIERS.get(f.get('qualifier'), f.get('qualifier') or '')}{HAZARDS.get(f.get('hazard'), f.get('hazard') or '')}{layer}、有効期間は{f['valid']}です。"})
            else:
                scenes.append({'kind': 'enroute', 'title': '経路上のSIGMET', 'focus': 'route', 'refs': [s['id'] for s in sig],
                               'narration': sig[0]['note'] if sig else 'シグメットの情報がありません。'})
    if bundle.get('sea'):
        s = bundle['sea']
        vals = '、'.join(f"{k.split()[0]}{v}{k.split()[1]}" for k, v in s['values'].items()) or 'データなし'
        scenes.append({'kind': 'sea', 'title': f"海域 {s['name']}", 'focus': 'sea', 'refs': ['sea'],
                       'narration': f"{s['name']}の海象と気象はモデル推定値で、{vals}です。"})
    scenes.append({'kind': 'notam', 'title': 'NOTAM・航行警報', 'focus': 'route', 'refs': ['notam', 'navwarn'],
                   'narration': 'ノータムと航行警報は、このシステムではまだ取得していません。正式な情報源で必ず確認してください。'})
    scenes.append({'kind': 'summary', 'title': 'まとめ', 'focus': 'route', 'refs': [],
                   'narration': '以上が自動収集データによる参考ブリーフィングです。出発前に航空局と気象庁の正式な航空気象情報、ノータム、航行警報を確認してください。'})
    for scene in scenes:
        scene['narration'] = spoken_times(scene['narration'])
    return validate({'title': f"{dep['icao']}→{arr['icao']} 気象ブリーフィング", 'scenes': scenes}, bundle, focus), {'provider': 'template'}


def write(bundle, focus, writer, checker):
    """Write with one AI, fact-check with another, and revise once if the check finds problems."""
    if writer == 'template':
        script, meta = template(bundle, focus)
    else:
        script, meta = from_ai(writer, bundle, focus)
    meta = {'writer': meta, 'checks': []}
    if checker in (None, 'none'):
        return script, meta
    result = check(checker, bundle, script)
    meta['checks'].append(result)
    if result['ok']:
        return script, meta
    if writer == 'template':
        raise ScriptError('定型原稿が事実確認で指摘を受けました: ' + '; '.join(i['problem'] for i in result['issues']))
    script, revised = from_ai(writer, bundle, focus, feedback=result['issues'])
    meta['writer'] = revised
    result = check(checker, bundle, script)
    meta['checks'].append(result)
    if not result['ok']:
        raise ScriptError('事実確認の指摘が修正後も残りました: ' + '; '.join(f"場面{i['scene']}: {i['problem']}" for i in result['issues']))
    return script, meta
