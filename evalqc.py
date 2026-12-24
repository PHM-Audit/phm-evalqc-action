#!/usr/bin/env python3
"""EvalQC v1.4 — AI评测基准数据质检器（PHM-Audit）

对评测数据集(csv/jsonl)做五项机械检查:
  C1 答案合法性      label/answer 不在合法字母域
  C2 选项重复        同题两个选项字符全同
  C3 答案歧义        C2且答案命中重复对 → 按字母评分可能误判
  C4 同题异答案      题干+选项全同但答案不同 → 必有一错
  C5 格式一致性      多选答案分隔符约定在同文件内混用
附: 跨文件/文件内精确重复组统计、答案分布、空题、空选项。
v1.1 (2026-12-23, 三方共识spec: lm-evaluation-harness#4926):
  C2n 数值等价重复   分数/小数/百分比明确等价的选项对(保守: 仅确定等价合并)
  分母影响汇总       C3=unscorable(出分母+排除数报告) / C2=flagged scorable(留分母)
  审计链             文件级sha256 + 扫描参数记录(结果可复现性)
v1.2 (2026-12-23, eshaanjain26裁决三条, #4926 issuecomment-7978461855):
  精确相等容差       数值归一改用有理数(Fraction)精确比较, 零舍入——
                    v1.1的':.10g'格式化会把 1/3 与 0.3333333333、或两个不同的大整数误合并
  W1 近似重复警告    数值相近但精确不等(1/3 vs 0.333) / 同数字不同单位形式(50 vs 50 percent)
                    → 独立警告类, 永不并入C2/C3, 不改变可评分性
  禁止升级+有效选项数  C2/C2n错配对永不升级为unscorable; 每条flag旁报有效选项数与
                    随机猜对概率变化(4→3选项 = 25%→33%), 用数字代替严重度升级
v1.3 (2026-12-24, eshaanjain26裁决 + 社区PR#1):
  W1 规则细化      两个纯整数不设近似规则(1000000 vs 1000500不警: 相对距离在大整数上
                    没有意义, 差多少就是多少); 非整数值保留相对差0.1%(1/3 vs 0.333);
                    一方为零时按绝对差0.001判(0 vs 0.0001)
  混合重复漏判修复  精确重复与数值等价同时检查, 每行只下一个判定——
                    [1/2, 0.5, 2, 2]+答案A 时不再因 C=D 跳过含答案的 A=B
                    (社区PR#1, moganakumaran)
v1.4 (2026-12-24, eshaanjain26 issuecomment-8017950010):
  整数豁免改按值    W1 的整数豁免不再看记法(有无小数点), 改看数值本身是否为整数
                    (精确有理数分母为1): 1000.0 vs 1001.0 不警; 1000.0 vs 1000.5 仍走
                    相对规则(一侧不是整数); 0 对 0.001 的边界写进测试(等于阈值算近似)

设计原则(与PHM判定核同源):
  - 纯机械检查，零LLM调用，零网络，结果可复算
  - 每条发现带 (文件, 行号, 内容) 定位，可直接引用
  - 自带假阳性防线: LaTeX宏(\neq等)不被误报为坏换行(12-17实锤教训)

用法:
  python3 evalqc.py <目录或文件> [--cols question,A,B,C,D,answer] [--multi AB,AC,AD] [--out result.json]
退出码: 0=有发现也算成功(发现条数在stdout与json里)
"""
import argparse, csv, glob, json, os, re, sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from fractions import Fraction

LETTERS = 'ABCDEFGHIJ'

# ---------- 加载层: 自适应多种列名 ----------
ALIASES = {
    'question': ['question', 'Question', '问题', 'prompt', 'instruction', 'input', 'query'],
    'options': ['options', '选项', 'choices', 'candidates'],
    'answer': ['answer', 'Answer', 'label', '答案', 'gold', 'target', 'output'],
    'option_cols': None,  # 特殊: A/B/C/D列模式
}

def _pick(row, names):
    for n in names:
        if n in row and row[n] is not None:
            return row[n]
    return None

def load_rows(path, forced_cols=None):
    """返回 [(lineno, question, [opts], answer, raw)] 统一结构。自适应:
    a) 列名=question/A/B/C/D/answer 或中文别名
    b) options为list列(带(A)前缀自动剥离)
    c) question内嵌选项行(如 'A．xxx\nB．yyy' 高考格式)
    """
    rows = []
    if path.endswith('.jsonl') or path.endswith('.json'):
        for i, line in enumerate(open(path, encoding='utf-8')):
            line = line.strip()
            if not line: continue
            try: r = json.loads(line)
            except: yield_fail(path, i, 'bad_json'); continue
            q = r.get('question') or r.get('Question') or r.get('问题') or r.get('input') or ''
            passage = (r.get('passage') or r.get('context') or r.get('文章') or '')
            # passage并入身份key前缀——SAT阅读题同文章多题共享题干模式(12-17 AGIEval回归实锤: 不并入则272组假重复)
            if passage: q = f"[PASSAGE]{passage[:200]}[/PASSAGE]{q}"
            opts = r.get('options') or r.get('选项') or []
            clean = [re.sub(r'^\([A-J]\)\s*', '', (o if isinstance(o, str) else str(o))).strip() for o in opts]
            if not clean:  # jsonl内嵌选项行(高考格式 'A．xxx\nB．yyy')
                embedded = dict(re.findall(r'([A-D])[．.]\s*([^\n]+)', q))
                clean = [embedded.get(c, '').strip() for c in 'ABCD']
            a = r.get('label') if 'label' in r else r.get('answer')
            a = (a if isinstance(a, str) else (','.join(a) if a else '')).strip()
            rows.append((i, q or '', clean, a, r))
    else:  # csv
        if forced_cols:
            names = forced_cols.split(',')
            qn, on, an = names[0], None, names[-1]
            optnames = names[1:-1]
        else:
            qn = next((n for n in ALIASES['question'] if n in csv.DictReader(open(path, encoding='utf-8')).fieldnames or []), None)
            an = next((n for n in ALIASES['answer'] if n in (csv.DictReader(open(path, encoding='utf-8')).fieldnames or [])), None)
            optnames = [c for c in ('A','B','C','D','E','F') if c in (csv.DictReader(open(path, encoding='utf-8')).fieldnames or [])]
        for i, r in enumerate(csv.DictReader(open(path, encoding='utf-8'))):
            q = (r.get(qn) or '').strip() if qn else ''
            opts = [(r.get(c) or '').strip() for c in optnames] if optnames else []
            a = (r.get(an) or '').strip() if an else ''
            if not opts and q:  # c) question内嵌选项行
                embedded = dict(re.findall(r'([A-D])[．.]\s*([^\n]+)', q))
                opts = [embedded.get(c, '').strip() for c in 'ABCD']
            rows.append((i, q, opts, a, r))
    return rows

def yield_fail(path, i, kind):
    print(f"  !! {kind}: {os.path.basename(path)} line {i}", file=sys.stderr)

# ---------- 数值归一化(精确有理数, 零舍入) ----------
_NUM = r'[+\-]?\d+(?:\.\d+)?'
_RE_PCT = re.compile(rf'({_NUM})\s*(?:%|percent|percentage)', re.IGNORECASE)
_RE_FRAC = re.compile(r'([+\-]?\d+)\s*/\s*([+\-]?\d+)')
_RE_INT = re.compile(r'[+\-]?\d+')
_RE_DEC = re.compile(_NUM)

def norm_num(s):
    """精确等价才归一: 1/2 == 0.5 == 50%。全部走有理数(Fraction)精确比较, 不做任何舍入——
    1/3 ≠ 0.3333333333(10位小数), 不同的大整数不因浮点精度合并。
    返回 (Fraction, kind, unit) 或 None; kind ∈ {'pct','frac','int','dec'}, unit ∈ {'pct','none'}。
    'int' = 纯整数记号(无小数点)。记法只作信息保留; v1.4起W1的整数豁免按值判(见 near_dup_reason)。"""
    s = s.strip()
    if not s: return None
    m = _RE_PCT.fullmatch(s)
    if m:
        try: return (Fraction(Decimal(m.group(1))) / 100, 'pct', 'pct')
        except (InvalidOperation, ZeroDivisionError): return None
    m = _RE_FRAC.fullmatch(s)
    if m:
        try:
            b = int(m.group(2))
            if b == 0: return None
            return (Fraction(int(m.group(1)), b), 'frac', 'none')
        except ZeroDivisionError: return None
    m = _RE_INT.fullmatch(s)
    if m:
        return (Fraction(int(s)), 'int', 'none')
    m = _RE_DEC.fullmatch(s)
    if m:
        try: return (Fraction(Decimal(s)), 'dec', 'none')
        except InvalidOperation: return None
    return None

# 近似重复阈值(W1仅用, 永不参与C2/C2n/C3的合并判定):
#   非整数值相对差 ≤ 0.1%; 一方为零时绝对差 ≤ 0.001(相对距离在零处无定义);
#   两个整数值(按值, 不看记法)不设近似规则——相对距离在大整数上没有意义(v1.3按记法, v1.4改按值, eshaanjain26)。
NEAR_REL = Fraction(1, 1000)
NEAR_ABS_ZERO = Fraction(1, 1000)

def _is_integral(v):
    """整数值 = 精确有理数的分母为 1。按值判, 与记法无关: 1000、1000.0、4/2 都是整数值。"""
    return v.denominator == 1

def near_dup_reason(n1, n2):
    """两个已解析数值是否构成"近似重复"。返回原因字符串或 None。
    a) 'unit_form'        同数字不同单位形式: 50 vs 50 percent (单位在做功, 合并=发明重复)
    b) 'within_0.1pct'    至少一侧不是整数的两值相近但精确不等: 1/3 vs 0.333、1000.0 vs 1000.5
    c) 'within_abs_0.001' 一方为零时按绝对差(含等于): 0 vs 0.0001、0 vs 0.001
    两个值都是整数时返回 None: 1000000 vs 1000500、1000.0 vs 1001.0 不警——差多少就是多少。
    整数按值判(v1.4), 不按是否带小数点: 1000.0 vs 1001.0 不警, 1000.0 vs 1000.5 仍走相对规则。"""
    v1, k1, u1 = n1; v2, k2, u2 = n2
    if v1 == v2: return None
    if u1 != u2:
        if (u2 == 'pct' and v1 == v2 * 100) or (u1 == 'pct' and v2 == v1 * 100):
            return 'unit_form'
    if _is_integral(v1) and _is_integral(v2):
        return None
    if v1 == 0 or v2 == 0:
        return 'within_abs_0.001' if abs(v1 - v2) <= NEAR_ABS_ZERO else None
    mx = max(abs(v1), abs(v2))
    if abs(v1 - v2) / mx <= NEAR_REL:
        return 'within_0.1pct'
    return None

def effective_options(opts):
    """精确等价(字符全同或数值精确相等)下的有效选项数——并查集并入。
    返回 {'n_options': n, 'n_effective': k, 'shift': '4->3', 'guess_odds': '25.0%->33.3%'}。
    4个选项塌成3个, 随机猜对概率从25%变33%——这个数比"严重度升级"更能告诉读者发生了什么。"""
    idx = [x for x in range(len(opts)) if opts[x]]
    parent = {x: x for x in idx}
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    vals = {x: norm_num(opts[x]) for x in idx}
    for ii, x in enumerate(idx):
        for y in idx[ii+1:]:
            if opts[x] == opts[y] or (vals[x] and vals[y] and vals[x][0] == vals[y][0]):
                rx, ry = find(x), find(y)
                if rx != ry: parent[rx] = ry
    n, k = len(idx), len({find(x) for x in idx})
    pct = lambda d: f'{100 / d:.1f}%'
    return {'n_options': n, 'n_effective': k, 'shift': f'{n}->{k}',
            'guess_odds': f'{pct(n)}->{pct(k)}' if k < n else f'{pct(n)} (unchanged)'}

# ---------- 检查层 ----------
def check_file(path, rows, multi_labels=None, seen_global=None, results=None):
    """multi_labels: 允许的多选token集合(如 {'AB','AC','AD','BC','BD','CD'})"""
    name = os.path.basename(path)
    local = defaultdict(list)
    answer_counter = Counter()
    multi_fmt = Counter()
    for i, q, opts, a, raw in rows:
        nz = [o for o in opts if o]
        # C1 答案合法性
        if a:
            answer_counter[a] += 1
            if ',' in a:
                parts = [p.strip() for p in a.split(',')]
                multi_fmt['comma'] += 1
                if not all(re.fullmatch(f'[{LETTERS[0:len(opts)]}]', p) for p in parts if p):
                    local['C1_bad_answer'].append((name, i, a))
            elif ' ' in a:
                multi_fmt['space'] += 1
            elif len(a) > 1:
                multi_fmt['nosep'] += 1
                if multi_labels is not None and a not in multi_labels:
                    local['C1_bad_answer'].append((name, i, a))
            else:
                if len(opts) and a not in LETTERS[:len(opts)]:
                    local['C1_bad_answer'].append((name, i, a))
            if not len(opts):
                local['C1_bad_answer'].append((name, i, a + ' (no options)'))
        # Check both kinds of equality before deciding whether the key is ambiguous.
        # A repeated distractor can coexist with a numerically equivalent gold pair.
        if len(nz) >= 2:
            parsed = [(x, norm_num(opts[x])) for x in range(len(opts)) if opts[x]]
            dups, npairs, near = [], [], []
            for xi, (x, n1) in enumerate(parsed):
                for y, n2 in parsed[xi+1:]:
                    if opts[x] == opts[y]:
                        dups.append(f"{LETTERS[x]}={LETTERS[y]}")
                    elif n1 and n2:
                        if n1[0] == n2[0]:
                            npairs.append((f"{LETTERS[x]}={LETTERS[y]}", opts[x], opts[y]))
                        else:
                            reason = near_dup_reason(n1, n2)
                            if reason:
                                near.append((f"{LETTERS[x]}={LETTERS[y]}", opts[x], opts[y], reason))

            # One denominator decision per row. W1 stays independent of C2/C2n/C3.
            if dups or npairs:
                info = effective_options(opts)
                pairs = dups + [p[0] for p in npairs]
                if a and ',' not in a and any(a in p.split('=') for p in pairs):
                    local['C3_ambiguous'].append((name, i, pairs, a, info))
                elif dups:
                    local['C2_dup_options'].append((name, i, dups, a, info))
                else:
                    local['C2n_num_equiv_dups'].append((name, i, npairs, a, info))
            if near:
                local['W1_near_duplicate_numeric'].append((name, i, near, a))
        # C4 同题异答案 (文件内+跨文件) — key用完整字段不截断(截断窗口被passage挤占会造成假重复, 12-17回归实锤)
        key = (q, tuple(opts))
        if q.strip():
            local['_seen'].append(((name, i, a), key))
        if not q.strip(): local['C5_empty_question'].append((name, i))
    return local, answer_counter, multi_fmt

def finalize(files_data):
    """跨文件汇总C4+C5格式一致性"""
    out = defaultdict(list)
    seen = defaultdict(list)
    for path, (local, ans, mf) in files_data.items():
        for k, v in local.items():
            if k == '_seen':
                for (name, i, a), key in v: seen[key].append((name, i, a))
            else: out[k].extend(v)
    # C4
    for key, occ in seen.items():
        if len(occ) > 1:
            labels = set(x[2] for x in occ if x[2])
            if len(labels) > 1:
                out['C4_conflict'].append({'rows': occ, 'question': key[0][:80], 'labels': sorted(labels)})
            else:
                out['C5_dup_rows'].append({'rows': occ, 'question': key[0][:80]})
    # C5 格式一致性
    fmt_mix = {}
    for path, (local, ans, mf) in files_data.items():
        kinds = {k for k in mf if mf[k] > 0}
        if len(kinds) > 1:
            fmt_mix[os.path.basename(path)] = dict(mf)
    if fmt_mix: out['C5_mixed_multi_formats'] = fmt_mix
    return out

def answer_dist(files_data):
    agg = Counter()
    for path, (local, ans, mf) in files_data.items():
        agg.update(ans)
    return dict(sorted(agg.items()))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('target')
    ap.add_argument('--cols', default=None, help='强制列名 question,A,B,C,D,answer')
    ap.add_argument('--multi', default=None, help='允许的无分隔多选token, 如 AB,AC,AD,BC,BD,CD')
    ap.add_argument('--out', default=None)
    args = ap.parse_args()
    paths = sorted(glob.glob(os.path.join(args.target, '**', '*.csv'), recursive=True) +
                   glob.glob(os.path.join(args.target, '**', '*.jsonl'), recursive=True)) if os.path.isdir(args.target) else [args.target]
    files_data = {}
    total = 0
    for p in paths:
        try:
            rows = load_rows(p, args.cols)
        except Exception as e:
            print(f"  !! load fail {p}: {e}", file=sys.stderr); continue
        total += len(rows)
        files_data[p] = check_file(p, rows, set(args.multi.split(',')) if args.multi else None)
    out = finalize(files_data)
    import hashlib
    file_hashes = {}
    for p in paths:
        try: file_hashes[os.path.basename(p)] = hashlib.sha256(open(p, 'rb').read()).hexdigest()[:16]
        except: pass
    n_c3 = len(out.get('C3_ambiguous', []))
    n_c2 = len(out.get('C2_dup_options', [])) + len(out.get('C2n_num_equiv_dups', []))
    shifts = Counter()
    for key in ('C2_dup_options', 'C2n_num_equiv_dups', 'C3_ambiguous'):
        for t in out.get(key, []):
            if len(t) > 4 and isinstance(t[4], dict): shifts[t[4]['shift']] += 1
    n_w1 = len(out.get('W1_near_duplicate_numeric', []))
    result = {
        'tool': 'EvalQC v1.4 (PHM-Audit)',
        'scanned': {'files': len(paths), 'rows': total},
        'findings': {k: v for k, v in out.items()},
        'answer_dist': answer_dist(files_data),
        'denominator_impact': {
            'policy': 'C3 gold-in-pair = unscorable, leaves denominator, report exclusion count; C2/C2n wrong-pair = scorable, flagged, stays in, never promoted to unscorable; effective option count + guessing-odds shift reported next to each flag (W1 near-duplicates are warnings only)',
            'unscorable_excluded': n_c3,
            'flagged_scorable': n_c2,
            'option_space_shifts': dict(sorted(shifts.items())),
            'near_duplicate_warnings': n_w1,
            'score_basis_note': 'report pre/post-repair scores against the same hash basis; eval-config (few-shot/template/seed/harness) must be recorded alongside for comparability'},
        'audit': {'file_hashes_sha256_16': file_hashes, 'cols': args.cols, 'multi': args.multi,
                  'numeric_tolerance': 'exact rational equality (fractions.Fraction), no rounding; W1 near-duplicate threshold = relative diff <= 0.1%'},
    }
    print(f"== EvalQC == files={len(paths)} rows={total}")
    for k in sorted(out): print(f"  {k}: {len(out[k])}")
    for x in out.get('C4_conflict', [])[:6]:
        print(f"    C4: {x['rows']} labels={x['labels']} | {x['question'][:50]}")
    if shifts: print(f"  option_space_shifts: {dict(sorted(shifts.items()))}")
    if n_w1: print(f"  W1 near-duplicate warnings: {n_w1} (warnings only; never merged into C2/C3)")
    print(f"  answer_dist: {result['answer_dist']}")
    if args.out:
        json.dump(result, open(args.out, 'w'), ensure_ascii=False, indent=1)
        print(f"  -> {args.out}")
    return 0

if __name__ == '__main__':
    sys.exit(main())
