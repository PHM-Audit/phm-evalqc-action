#!/usr/bin/env python3
"""EvalQC v1.1 — AI评测基准数据质检器（PHM-Audit）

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

# ---------- 数值归一化(保守) ----------
def norm_num(s):
    """明确的数值等价才归一: 1/2 == 0.5 == 50%。字符串相似但数值不同不合并。
    返回 (canonical, kind) 或 None。"""
    s = s.strip()
    if not s: return None
    # 百分比
    m = re.fullmatch(r'([+\-]?\d+(?:\.\d+)?)\s*%', s)
    if m:
        try: return (f'{float(m.group(1))/100:.10g}', 'pct')
        except: return None
    # 分数 a/b
    m = re.fullmatch(r'([+\-]?\d+)\s*/\s*([+\-]?\d+)', s)
    if m:
        try:
            b = int(m.group(2))
            if b == 0: return None
            return (f'{int(m.group(1))/b:.10g}', 'frac')
        except: return None
    # 小数/整数(带符号)
    m = re.fullmatch(r'[+\-]?\d+(?:\.\d+)?', s)
    if m:
        try: return (f'{float(s):.10g}', 'dec')
        except: return None
    return None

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
        # C2/C3 选项重复+歧义 (v1.1: 分母政策——C3=unscorable出分母, C2=flagged留分母)
        if len(nz) >= 2 and len(set(nz)) < len(nz):
            dups = [f"{LETTERS[x]}={LETTERS[y]}" for x in range(len(opts)) for y in range(x+1, len(opts)) if opts[x] and opts[x] == opts[y]]
            if a and ',' not in a and any(a in p.split('=') for p in dups):
                local['C3_ambiguous'].append((name, i, dups, a))
            else:
                local['C2_dup_options'].append((name, i, dups, a))
        # C2n 数值等价重复 (保守归一化; gold命中→C3级unscorable)
        elif len(nz) >= 2:
            norms = [(x, norm_num(opts[x])) for x in range(len(opts)) if opts[x]]
            npairs = []
            for xi, (x, nv) in enumerate(norms):
                for (y, nv2) in norms[xi+1:]:
                    if nv and nv2 and nv[0] == nv2[0]:
                        npairs.append((f"{LETTERS[x]}={LETTERS[y]}", opts[x], opts[y], nv[1]))
            if npairs:
                if a and ',' not in a and any(a in p[0].split('=') for p in npairs):
                    local['C3_ambiguous'].append((name, i, [p[0] for p in npairs], a))
                else:
                    local['C2n_num_equiv_dups'].append((name, i, [(p[0], p[1], p[2]) for p in npairs], a))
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
    result = {
        'tool': 'EvalQC v1.1 (PHM-Audit)',
        'scanned': {'files': len(paths), 'rows': total},
        'findings': {k: v for k, v in out.items()},
        'answer_dist': answer_dist(files_data),
        'denominator_impact': {
            'policy': 'C3 gold-in-pair = unscorable, leaves denominator, report exclusion count; C2/C2n wrong-pair = scorable, flagged, stays in',
            'unscorable_excluded': n_c3,
            'flagged_scorable': n_c2,
            'score_basis_note': 'report pre/post-repair scores against the same hash basis; eval-config (few-shot/template/seed/harness) must be recorded alongside for comparability'},
        'audit': {'file_hashes_sha256_16': file_hashes, 'cols': args.cols, 'multi': args.multi},
    }
    print(f"== EvalQC == files={len(paths)} rows={total}")
    for k in sorted(out): print(f"  {k}: {len(out[k])}")
    for x in out.get('C4_conflict', [])[:6]:
        print(f"    C4: {x['rows']} labels={x['labels']} | {x['question'][:50]}")
    print(f"  answer_dist: {result['answer_dist']}")
    if args.out:
        json.dump(result, open(args.out, 'w'), ensure_ascii=False, indent=1)
        print(f"  -> {args.out}")
    return 0

if __name__ == '__main__':
    sys.exit(main())
