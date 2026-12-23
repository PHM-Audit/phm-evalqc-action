#!/usr/bin/env python3
"""EvalQC v1.2 回归测试（零依赖，python3 -m unittest）

覆盖 lm-evaluation-harness#4926 三方评审达成的三条裁决
（eshaanjain26, issuecomment-7978461855）:
  T1 精确相等容差 —— 1/3 vs 0.333 / 1/3 vs 0.3333333333 不并入 C2n/C3
  T2 近似重复单列 —— 1/3 vs 0.333、50 vs 50 percent → W1 警告，永不并入 C2/C3
  T3 禁止升级 + 有效选项数 —— 错配对保持可评分，flag 旁报 4→3（25%→33%）
外加 v1.1 自抓的两处舍入 bug 的回归（10 位有效数字误合并 / 大整数浮点精度误合并）。
"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import evalqc

def run(opts, answer='A'):
    rows = [(0, 'q', list(opts), answer, {})]
    local, _, _ = evalqc.check_file('synth.jsonl', rows)
    return local

class TestExactEquality(unittest.TestCase):
    def test_true_equivalence_merges(self):
        loc = run(['1/2', '0.5', '50%', '2'], answer='D')
        self.assertEqual(len(loc['C2n_num_equiv_dups']), 1)
        self.assertEqual(len(loc['C3_ambiguous']), 0)
        self.assertEqual(len(loc['W1_near_duplicate_numeric']), 0)
        info = loc['C2n_num_equiv_dups'][0][4]
        self.assertEqual((info['n_options'], info['n_effective']), (4, 2))
        self.assertEqual(info['guess_odds'], '25.0%->50.0%')

    def test_one_third_vs_rounded_decimal_never_merges(self):
        # v1.1 的 :.10g 舍入会把这两项误合并——精确相等容差下必须分开
        for other in ('0.333', '0.3333333333'):
            loc = run(['1/3', other, '2/3', '1'], answer='A')
            self.assertNotIn('C2n_num_equiv_dups', loc, other)
            self.assertNotIn('C3_ambiguous', loc, other)

    def test_distinct_large_integers_never_merge(self):
        # v1.1 的 float 精度把两个 20 位整数压成同一个值——必须分开
        loc = run(['12345678901234567890', '12345678901234567891', '5', '6'], answer='A')
        self.assertNotIn('C2n_num_equiv_dups', loc)
        self.assertNotIn('C3_ambiguous', loc)

    def test_percent_words_are_equivalent(self):
        # gold 不在等价对上(A=B) → C2n 可评分；若 gold 落在 A/B 则应升级为 C3(见下一条)
        loc = run(['50%', '50 percent', '60%', '70%'], answer='C')
        self.assertEqual(len(loc['C2n_num_equiv_dups']), 1)
        self.assertEqual(len(loc['W1_near_duplicate_numeric']), 0)
        loc3 = run(['50%', '50 percent', '60%', '70%'], answer='B')
        self.assertEqual(len(loc3['C3_ambiguous']), 1)

    def test_string_similar_but_different_values_untouched(self):
        loc = run(['0.51', '0.52', '0.53', '0.54'], answer='A')
        for k in ('C2n_num_equiv_dups', 'C3_ambiguous', 'W1_near_duplicate_numeric'):
            self.assertNotIn(k, loc)

    def test_zero_denominator_rejected(self):
        self.assertIsNone(evalqc.norm_num('1/0'))
        loc = run(['1/0', '1', '2', '3'], answer='A')
        self.assertNotIn('C2n_num_equiv_dups', loc)

class TestNearDuplicateWarning(unittest.TestCase):
    def test_one_third_vs_0_333_is_warning_only(self):
        loc = run(['1/3', '0.333', '2/3', '1'], answer='A')
        self.assertEqual(len(loc['W1_near_duplicate_numeric']), 1)
        self.assertIn('within_0.1pct', [n[3] for n in loc['W1_near_duplicate_numeric'][0][2]])
        self.assertNotIn('C2n_num_equiv_dups', loc)
        self.assertNotIn('C3_ambiguous', loc)

    def test_unit_form_difference_is_warning_only(self):
        loc = run(['50', '50 percent', '60', '70'], answer='A')
        self.assertEqual(len(loc['W1_near_duplicate_numeric']), 1)
        self.assertEqual(loc['W1_near_duplicate_numeric'][0][2][0][3], 'unit_form')
        self.assertNotIn('C2n_num_equiv_dups', loc)

    def test_warning_never_changes_scorability(self):
        # gold 落在近似重复对上也不升级——近似对不是重复对
        loc = run(['1/3', '0.333', '2/3', '1'], answer='A')
        self.assertNotIn('C3_ambiguous', loc)

    def test_far_apart_values_not_warned(self):
        loc = run(['1', '10', '100', '1000'], answer='A')
        self.assertNotIn('W1_near_duplicate_numeric', loc)

class TestNeverPromoteAndEffectiveOptions(unittest.TestCase):
    def test_wrong_pair_stays_scorable_with_shift(self):
        loc = run(['alpha', 'beta', 'beta', 'gamma'], answer='A')
        self.assertEqual(len(loc['C2_dup_options']), 1)
        self.assertEqual(len(loc['C3_ambiguous']), 0)
        info = loc['C2_dup_options'][0][4]
        self.assertEqual((info['n_options'], info['n_effective']), (4, 3))
        self.assertEqual(info['shift'], '4->3')
        self.assertEqual(info['guess_odds'], '25.0%->33.3%')

    def test_gold_in_pair_is_unscorable_with_shift(self):
        loc = run(['alpha', 'beta', 'beta', 'gamma'], answer='B')
        self.assertEqual(len(loc['C3_ambiguous']), 1)
        self.assertEqual(len(loc['C2_dup_options']), 0)
        self.assertEqual(loc['C3_ambiguous'][0][4]['shift'], '4->3')

    def test_numeric_wrong_pair_stays_scorable(self):
        loc = run(['1/2', '0.5', '3', '4'], answer='C')
        self.assertEqual(len(loc['C2n_num_equiv_dups']), 1)
        self.assertEqual(len(loc['C3_ambiguous']), 0)
        self.assertEqual(loc['C2n_num_equiv_dups'][0][4]['guess_odds'], '25.0%->33.3%')

    def test_three_way_collapse(self):
        loc = run(['1/2', '0.5', '50%', '2'], answer='D')
        self.assertEqual(loc['C2n_num_equiv_dups'][0][4]['shift'], '4->2')

    def test_unchanged_option_space(self):
        info = evalqc.effective_options(['a', 'b', 'c', 'd'])
        self.assertEqual(info['guess_odds'], '25.0% (unchanged)')

class TestDeterminism(unittest.TestCase):
    def test_same_input_same_output(self):
        opts = ['1/3', '0.333', '1/2', '50%']
        a = run(opts); b = run(opts)
        self.assertEqual(dict(a), dict(b))
        # 选项列表未被就地修改（纯函数）
        self.assertEqual(opts, ['1/3', '0.333', '1/2', '50%'])

if __name__ == '__main__':
    unittest.main()
