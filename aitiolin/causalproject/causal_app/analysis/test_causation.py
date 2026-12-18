"""PN, PS and PNS of a reviewed comparison. Pure functions: no Django, no network.

How often the bootstrap intervals contain the truth is simulated only on request, because it takes
several minutes: AITIOLIN_COVERAGE_DATASETS=1000 python manage.py test causal_app.analysis.test_causation
"""
import os
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from causal_app.analysis import causation
from causal_app.analysis.causation import Shares, probabilities_of_causation, ranges
from causal_app.analysis.checks import run_checks
from causal_app.analysis.engine import AnalysisError, analyze, counterfactual_shares, key, prepare, validate_spec

DAG = {'nodes': [{'name': v} for v in ['T', 'Y', 'X', 'Z']],
       'edges': [{'source': a, 'target': b} for a, b in [('X', 'T'), ('X', 'Y'), ('T', 'Y'), ('Z', 'Y')]]}
METHODS = ('linear_regression', 'logistic_regression', 'propensity_score_weighting', 'propensity_score_matching')


def spec(**changes):
    s = {'treatment': 'T', 'outcome': 'Y', 'control_value': '0', 'treatment_value': '1', 'outcome_kind': 'binary', 'event_value': '1',
         'method': 'logistic_regression', 'covariates': [{'name': 'X', 'kind': 'numeric'}], 'reviewed': True,
         'independent_units': True, 'uncertainty': 'none'}
    s.update(changes)
    return s


def population(rows, prevents=False, seed=7):
    """Both outcomes of everyone, so that the true PN, PS and PNS are known. X confounds."""
    rng = np.random.default_rng(seed)
    logistic = lambda z: 1 / (1 + np.exp(-z))
    x, u = rng.normal(size=rows), rng.random(rows)
    t = rng.random(rows) < logistic(.9 * x)
    without = u < logistic(-1.2 + .8 * x)
    with_ = (rng.random(rows) if prevents else u) < logistic(.1 + .8 * x)
    y = np.where(t, with_, without)
    truth = {'PN': np.mean(~without[t & y]), 'PS': np.mean(with_[~t & ~y]), 'PNS': np.mean(with_ & ~without)}
    return pd.DataFrame({'T': t.astype(int), 'Y': y.astype(int), 'X': x, 'Z': rng.normal(size=rows)}), truth


def block(frame, **changes):
    return analyze(frame, DAG, spec(**changes))['probabilities_of_causation']


def quantity(result, name):
    return next(item for item in result['quantities'] if item['id'] == name)


class FormulaTests(unittest.TestCase):
    def test_the_example_of_the_explanation(self):
        # 40 of 100 treated had the event, 10 of 100 would have had it anyway: at least 30 of the 40 needed it.
        low, high = ranges(Shares(treated=.4, treated_without=.1, control=.1, control_with=.4, treated_rows=.5))['PN']
        self.assertAlmostEqual(low, .75)
        self.assertEqual(high, 1)

    def test_every_possible_population_lies_inside_and_both_ends_are_reached(self):
        # Ten people per group. For fixed shares, try every number of people who have the event either way.
        reached = {}
        for with_event in range(0, 11):
            for without_event in range(0, 11):
                for both in range(max(0, with_event + without_event - 10), min(with_event, without_event) + 1):
                    difference = with_event - both
                    shares = Shares(with_event / 10, without_event / 10, without_event / 10, with_event / 10, .5)
                    limits = ranges(shares)
                    truth = {'PN': difference / with_event if with_event else None,
                             'PS': difference / (10 - without_event) if without_event < 10 else None, 'PNS': difference / 10}
                    for name, value in truth.items():
                        if value is None:
                            self.assertIsNone(limits[name])
                            continue
                        low, high = limits[name]
                        self.assertTrue(low - 1e-12 <= value <= high + 1e-12, (name, shares, value, limits[name]))
                        reached.setdefault((name, with_event, without_event, low, high), []).append(value)
        for (_name, _with, _without, low, high), values in reached.items():
            self.assertAlmostEqual(min(values), low)
            self.assertAlmostEqual(max(values), high)

    def test_the_published_formulas(self):
        # Tian and Pearl (2000), written with P(y_x) and the joint distribution of treatment and outcome.
        rng = np.random.default_rng(1)
        for _ in range(500):
            r1, c1, r0, c0, p = rng.random(5)
            xy, xn, oy, on = p * r1, p * (1 - r1), (1 - p) * r0, (1 - p) * (1 - r0)
            y = xy + oy
            treated, untreated = xy + (1 - p) * c0, oy + p * c1  # P(y_x) and P(y_x')
            expected = {
                'PN': (max(0, (y - untreated) / xy), min(1, (1 - untreated - on) / xy)),
                'PS': (max(0, (treated - y) / on), min(1, (treated - xy) / on)),
                'PNS': (max(0, treated - untreated, y - untreated, treated - y),
                        min(treated, 1 - untreated, xy + on, treated - untreated + xn + oy))}
            for name, limits in ranges(Shares(r1, c1, r0, c0, p)).items():
                np.testing.assert_allclose(limits, expected[name], atol=1e-9, err_msg=name)


class EstimateTests(unittest.TestCase):
    def test_the_shares_are_those_of_the_effects_the_app_reports(self):
        frame, _ = population(800)
        both = [{'name': 'X', 'kind': 'numeric'}, {'name': 'Z', 'kind': 'numeric'}]
        cases = [{'method': method, 'covariates': both} for method in METHODS]
        cases += [{'method': method, 'covariates': both, 'interactions': ['X']} for method in METHODS[:2]]
        for case in cases:
            with self.subTest(**case):
                without, with_ = counterfactual_shares(prepare(frame, validate_spec(spec(**case))))
                observed = frame.groupby('T')['Y'].mean()
                self.assertAlmostEqual(observed[1] - without, analyze(frame, DAG, spec(**case, estimand='ATT'))['estimated_effect'], places=7)
                self.assertAlmostEqual(with_ - observed[0], analyze(frame, DAG, spec(**case, estimand='ATC'))['estimated_effect'], places=7)

    def test_single_values_hit_the_truth_where_the_assumption_holds(self):
        # The average over several populations: one alone can be off by .02 through chance.
        populations = [population(20000, seed=seed) for seed in range(8)]
        for method in METHODS[1:]:
            results = [(block(frame, method=method, monotonic_effect=True), truth) for frame, truth in populations]
            self.assertTrue(all(result['single_values'] for result, _ in results))
            for name in ('PN', 'PS', 'PNS'):
                with self.subTest(method=method, quantity=name):
                    errors = [quantity(result, name)['value'] - truth[name] for result, truth in results]
                    self.assertAlmostEqual(np.mean(errors), 0, delta=.015)

    def test_ranges_contain_the_truth_where_it_does_not(self):
        frame, truth = population(40000, prevents=True)
        result, assumed = block(frame), block(frame, monotonic_effect=True)
        for name, value in truth.items():
            with self.subTest(quantity=name):
                item = quantity(result, name)
                self.assertLess(item['lower'], value)
                self.assertGreater(item['upper'], value)
                self.assertIsNone(item['value'])
                # Why there is no single value without being asked for: here it would be far too low.
                self.assertLess(quantity(assumed, name)['value'], value - .05)

    def test_they_do_not_depend_on_the_target_population(self):
        frame, _ = population(800)
        self.assertEqual(block(frame, estimand='ATE'), block(frame, estimand='ATT'))

    def test_the_questions_name_the_groups_they_count(self):
        frame, _ = population(800)
        result = block(frame)
        treated_event = int(((frame['T'] == 1) & (frame['Y'] == 1)).sum())
        self.assertEqual(quantity(result, 'PN')['observations'], treated_event)
        self.assertEqual(quantity(result, 'PN')['question'],
                         f'Of the {treated_event} observations with T = 1 and Y = 1: what share would not have had Y = 1 under T = 0?')
        self.assertEqual(quantity(result, 'PS')['observations'], int(((frame['T'] == 0) & (frame['Y'] == 0)).sum()))
        self.assertEqual(quantity(result, 'PNS')['observations'], 800)


class LimitTests(unittest.TestCase):
    def test_comparisons_it_does_not_fit(self):
        frame, _ = population(400)
        for case in ({'outcome': 'Z', 'outcome_kind': 'continuous', 'method': 'linear_regression'},
                     {'method': 'descriptive_difference', 'covariates': []},
                     {'treatment': 'X', 'treatment_kind': 'continuous', 'control_value': -.5, 'treatment_value': .5, 'covariates': []}):
            with self.subTest(case):
                dag = {'nodes': DAG['nodes'], 'edges': [{'source': 'X', 'target': 'Y'}, {'source': 'T', 'target': 'Z'}, {'source': 'T', 'target': 'Y'}]}
                case = {'covariates': [], **case}
                result = analyze(frame, dag, spec(**case))['probabilities_of_causation']
                self.assertEqual(result['status'], 'not_applicable')
                self.assertTrue(result['reason'])
                with self.assertRaises(AnalysisError) as caught:
                    validate_spec(spec(**case, monotonic_effect=True))
                self.assertEqual(caught.exception.code, 'unsupported_configuration')

    def test_the_assumption_is_recorded_only_when_made(self):
        self.assertIs(validate_spec(spec(monotonic_effect=True))['monotonic_effect'], True)
        self.assertNotIn('monotonic_effect', validate_spec(spec()))
        self.assertEqual(validate_spec(spec(monotonic_effect=False)), validate_spec(spec()))
        with self.assertRaises(AnalysisError):
            validate_spec(spec(monotonic_effect='yes'))

    def test_an_effect_that_contradicts_the_assumption_gives_no_single_value(self):
        frame, _ = population(2000)
        result = block(frame, control_value='1', treatment_value='0', monotonic_effect=True)
        self.assertFalse(result['single_values'])
        self.assertEqual([item['value'] for item in result['quantities']], [None] * 3)
        self.assertEqual([item['lower'] for item in result['quantities']], [0] * 3)
        notes = ' '.join(result['notes'])
        self.assertIn('do not go together', notes)
        self.assertIn('select the other outcome value as the event', notes)
        # Asked the other way round it is the same question as the original comparison.
        prevented = block(frame, control_value='1', treatment_value='0', event_value='0')
        original = block(frame)
        self.assertAlmostEqual(quantity(prevented, 'PN')['lower'], quantity(original, 'PS')['lower'], places=6)
        self.assertAlmostEqual(quantity(prevented, 'PNS')['upper'], quantity(original, 'PNS')['upper'], places=6)

    def test_impossible_shares_are_reported_and_not_clipped(self):
        frame, _ = population(400)
        with mock.patch('causal_app.analysis.engine.counterfactual_shares', return_value=(-.04, .5)):
            result = block(frame)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('-4.0% for the treated', result['reason'])
        self.assertIsNone(causation.method_ranges(prepare(frame, validate_spec(spec())), lambda _d: (.2, 1.2)))

    def test_no_case_to_ask_about(self):
        frame, _ = population(400)
        frame.loc[frame['T'] == 1, 'Y'] = 0
        result = block(frame, method='propensity_score_weighting')
        self.assertEqual(quantity(result, 'PN')['status'], 'unavailable')
        self.assertIsNone(quantity(result, 'PN')['lower'])
        self.assertEqual(quantity(result, 'PS')['status'], 'available')

    def test_few_cases_are_pointed_out(self):
        frame, _ = population(400)
        cases = frame.index[(frame['T'] == 1) & (frame['Y'] == 1)]
        frame.loc[cases[4:], 'Y'] = 0
        self.assertIn('PN rests on only 4 observations.', block(frame, method='propensity_score_weighting')['notes'])


class IntervalTests(unittest.TestCase):
    def test_a_bootstrap_interval_surrounds_the_range_or_the_value(self):
        frame, _ = population(1500)
        for method in METHODS[:3]:
            for assumed in (False, True):
                with self.subTest(method=method, assumed=assumed):
                    result = block(frame, method=method, uncertainty='auto', bootstrap_reps=100, monotonic_effect=assumed)
                    self.assertEqual(result['interval']['status'], 'available')
                    for item in result['quantities']:
                        self.assertLess(item['interval']['lower'], item['lower'])
                        self.assertGreaterEqual(item['interval']['upper'], item['value'] if assumed else item['upper'])
                    if assumed:
                        self.assertLess(quantity(result, 'PNS')['interval']['upper'], quantity(result, 'PNS')['upper'])
                    again = block(frame, method=method, uncertainty='auto', bootstrap_reps=100, monotonic_effect=assumed)
                    self.assertEqual(result, again)

    def test_the_interval_is_missing_with_a_reason(self):
        frame, _ = population(1500)
        large, _ = population(10001)
        for label, reason, data, changes in (
                ('switched off', 'Not requested', frame, {}),
                ('matching', 'not valid for matching', frame, {'method': 'propensity_score_matching', 'uncertainty': 'auto'}),
                ('too many rows', '10,000 observations', large, {'uncertainty': 'auto'})):
            with self.subTest(label):
                result = block(data, **changes)
                self.assertEqual(result['interval']['status'], 'unavailable')
                self.assertIn(reason, result['interval']['reason'])
                self.assertEqual([item['interval'] for item in result['quantities']], [None] * 3)
                self.assertIsNotNone(quantity(result, 'PN')['lower'])


    def interval_of(self, frame, counterfactual, **changes):
        d = prepare(frame, validate_spec(spec(uncertainty='auto', **changes)))
        return probabilities_of_causation(d, counterfactual, key)

    def every(self, step, then, otherwise):
        """Estimates for the bootstrap samples: each `step`-th one is different. The first call is the estimate itself."""
        calls = iter(range(10 ** 6))

        def estimate(d):
            call = next(calls)
            # Some spread, and the same for the same sample whatever happens to the others.
            return then() if call and call % step == 0 else (otherwise[0] + d.y.mean() / 50, otherwise[1])
        return estimate

    def test_a_sample_with_an_impossible_share_counts_like_a_failed_one(self):
        frame, _ = population(600)

        def failed():
            raise AnalysisError('no fit')
        for assumed in (False, True):
            changes = {'monotonic_effect': True} if assumed else {}
            for impossible in ((-.08, .5), (.1, 1.12)):
                with self.subTest(assumed=assumed, impossible=impossible):
                    rejected = self.interval_of(frame, self.every(20, lambda: impossible, (.1, .5)), **changes)
                    missing = self.interval_of(frame, self.every(20, failed, (.1, .5)), **changes)
                    self.assertEqual([item['interval'] for item in rejected['quantities']],
                                     [item['interval'] for item in missing['quantities']])
                    self.assertEqual(rejected['interval']['rejected_replicates'], {'failed_fits': 0, 'impossible_shares': 10})
                    self.assertEqual(missing['interval']['rejected_replicates'], {'failed_fits': 10, 'impossible_shares': 0})
                    self.assertEqual(rejected['interval']['successful_replicates'], 190)

    def test_too_many_impossible_samples_leave_no_interval(self):
        frame, _ = population(600)
        result = self.interval_of(frame, self.every(8, lambda: (-.08, .5), (.1, .5)))
        self.assertEqual(result['status'], 'available')
        self.assertEqual(result['interval']['status'], 'unavailable')
        self.assertIn('In 25 of 200 bootstrap samples the model put a share outside 0–100%', result['interval']['reason'])
        self.assertEqual(result['interval']['rejected_replicates']['impossible_shares'], 25)
        self.assertEqual([item['interval'] for item in result['quantities']], [None] * 3)

    def test_linear_regression_of_a_rare_event_rejects_samples(self):
        # The case this rule is for: nobody in the model's own words has a negative chance of the event.
        rng = np.random.default_rng(5)
        x, t = rng.random(300), rng.random(300) < .5
        frame = pd.DataFrame({'T': t.astype(int), 'Y': (rng.random(300) < np.where(t, .25, .02) + .02 * x).astype(int), 'X': x})
        interval = self.interval_of(frame, counterfactual_shares, method='linear_regression')['interval']
        rejected = interval['rejected_replicates']['impossible_shares']
        self.assertGreater(rejected, 0)
        self.assertEqual(interval['successful_replicates'], 200 - rejected)

    def test_samples_are_counted_for_each_quantity(self):
        frame, _ = population(600)
        for cases, shown in ((4, True), (1, False)):
            with self.subTest(cases=cases):
                rare = frame.copy()
                rare.loc[rare.index[(rare['T'] == 1) & (rare['Y'] == 1)][cases:], 'Y'] = 0
                result = self.interval_of(rare, lambda _d: (.001, .2))
                used = result['interval']['successful_replicates_by_quantity']
                self.assertLess(used['PN'], 200)
                self.assertEqual((used['PS'], used['PNS']), (200, 200))
                self.assertEqual(quantity(result, 'PN')['interval'] is not None, shown)
                self.assertIsNotNone(quantity(result, 'PNS')['interval'])
                note = f"PN has no bootstrap interval: only {used['PN']} of 200 samples"
                self.assertEqual(any(text.startswith(note) for text in result['notes']), not shown)


    def test_an_interval_that_rests_on_few_cases_of_the_other_group_is_doubted(self):
        # PN needs the share of the treated without treatment, which is learned from the controls; PS the reverse.
        frame, _ = population(3000)
        for name, group, outcome, words in (('PN', 0, 1, 'controls with Y = 1'), ('PS', 1, 0, 'treated observations without Y = 1')):
            cases = frame.index[(frame['T'] == group) & (frame['Y'] == outcome)]
            for count in (0, 3, 19, 20):
                with self.subTest(quantity=name, count=count):
                    few = frame.copy()
                    few.loc[cases[count:], 'Y'] = 1 - outcome
                    result = self.interval_of(few, counterfactual_shares, method='propensity_score_weighting')
                    notes = [note for note in result['notes'] if 'interval' in note]
                    self.assertEqual(quantity(result, name)['interval'] is None, count == 0)
                    if count == 20:
                        self.assertEqual(notes, [])
                    elif count:
                        self.assertEqual(notes, [f'The bootstrap interval of {name} may be too narrow: it depends on only {count} {words}.'])
                    else:
                        self.assertEqual(notes, [f'{name} has no bootstrap interval: there are no {words}, so the samples cannot show how uncertain it is.'])
                    # The other two keep theirs.
                    self.assertEqual(sum(item['interval'] is None for item in result['quantities']), int(count == 0))

    def test_the_same_at_the_other_end_of_the_scale(self):
        # Nearly every control with the event, or nearly no treated observation: the upper end of PN, or of PS,
        # rests on the few others, and that of PNS with it.
        frame, _ = population(3000)
        for names, group, outcome, words in (('PN and PNS', 0, 0, 'controls without Y = 1'),
                                             ('PS and PNS', 1, 1, 'treated observations with Y = 1')):
            cases = frame.index[(frame['T'] == group) & (frame['Y'] == outcome)]
            for count in (0, 1, 19, 20):
                with self.subTest(quantities=names, count=count):
                    few = frame.copy()
                    few.loc[cases[count:], 'Y'] = 1 - outcome
                    result = self.interval_of(few, counterfactual_shares, method='propensity_score_weighting')
                    notes = [note for note in result['notes'] if 'too narrow' in note or 'there are no' in note]
                    for name in names.split(' and '):
                        self.assertEqual(quantity(result, name)['interval'] is None, count == 0)
                    if count == 20:
                        self.assertEqual(notes, [])
                    elif count:
                        one = words.replace('controls', 'control').replace('observations', 'observation') if count == 1 else words
                        self.assertEqual(notes, [f'The bootstrap intervals of {names} may be too narrow: they depend on only {count} {one}.'])
                    else:
                        self.assertEqual(notes, [f'{names} have no bootstrap interval: there are no {words}, so the samples cannot show '
                                                 'how uncertain they are.'])

    def test_an_interval_that_no_sample_can_move_is_not_shown(self):
        # All of a group with the same outcome: every sample repeats the same share. An interval from 0% to 0% says
        # as little about the uncertainty as one from 100% to 100%.
        frame, _ = population(600)
        treated = frame['T'] == 1
        none = '{} no bootstrap interval: there are no {}, so the samples cannot show how uncertain {}.'
        for label, same, shown, notes in (
                ('every control has the event', [(~treated, 1)], set(), [none.format('PN and PNS have', 'controls without Y = 1', 'they are')]),
                ('no control has it', [(~treated, 0)], {'PS', 'PNS'}, [none.format('PN has', 'controls with Y = 1', 'it is')]),
                ('no treated observation has it', [(treated, 0)], set(),
                 [none.format('PS and PNS have', 'treated observations with Y = 1', 'they are')]),
                ('every treated observation has it', [(treated, 1)], {'PN', 'PNS'},
                 [none.format('PS has', 'treated observations without Y = 1', 'it is')]),
                ('the groups have no outcome in common', [(treated, 1), (~treated, 0)], set(),
                 [none.format('PN has', 'controls with Y = 1', 'it is'), none.format('PS has', 'treated observations without Y = 1', 'it is'),
                  none.format('PNS has', 'controls with Y = 1 and no treated observations without Y = 1', 'it is')])):
            data = frame.copy()
            for rows, outcome in same:
                data.loc[rows, 'Y'] = outcome
            for method in ('propensity_score_weighting', 'logistic_regression'):
                if method == 'logistic_regression' and len(same) == 2:
                    continue  # separated: no estimate at all
                with self.subTest(label, method=method):
                    result = self.interval_of(data, counterfactual_shares, method=method)
                    self.assertEqual(result['status'], 'available')
                    intervals = {item['id']: item['interval'] for item in result['quantities'] if item['interval']}
                    self.assertEqual(set(intervals), shown)
                    for interval in intervals.values():
                        self.assertGreater(interval['upper'] - interval['lower'], .01)
                    self.assertEqual([note for note in result['notes'] if 'no bootstrap interval' in note], notes)
                    self.assertEqual(result['interval']['status'], 'available' if shown else 'unavailable')
                    self.assertEqual(result['interval']['requested_replicates'], 200)
                    if not shown:
                        self.assertIn('same outcome', result['interval']['reason'])
                        self.assertNotIn('level', result['interval'])


    def test_linear_regression_keeps_an_interval_that_its_samples_move(self):
        # No control has the event. Weighting and logistic regression then put the share of the treated without the
        # treatment at 0 in every sample. Linear regression draws one line through both groups, so its samples differ
        # and the interval stays. Without an adjustment variable there is no line, and every sample says 0 again.
        frame, _ = population(600)
        frame.loc[frame['T'] == 0, 'Y'] = 0
        none = 'PN has no bootstrap interval: there are no controls with Y = 1, so the samples cannot show how uncertain it is.'
        doubted = 'The bootstrap interval of PN may be too narrow: there are no controls with Y = 1.'
        for label, changes, shown in (('one line through both groups', {}, True), ('no adjustment variable', {'covariates': []}, False)):
            with self.subTest(label):
                result = self.interval_of(frame, counterfactual_shares, method='linear_regression', **changes)
                item = quantity(result, 'PN')
                self.assertEqual(item['interval'] is not None, shown)
                self.assertEqual([note for note in result['notes'] if 'controls with Y = 1' in note], [doubted if shown else none])
                if shown:
                    self.assertLess(item['interval']['lower'], item['lower'] - .01)
                    self.assertEqual(result['interval']['status'], 'available')

    def test_a_category_with_one_row_does_not_cost_the_intervals(self):
        # One bootstrap sample in three lacks such a row. The category is then left out of that sample's model. The
        # regressions counted the sample as failed before, and with one or two such rows too many failed for an interval.
        frame, _ = population(1500)
        frame['G'] = np.random.default_rng(3).choice(['a', 'b', 'c'], len(frame))
        own, reference, once = frame.copy(), frame.copy(), frame.assign(Flag=0)
        own.loc[7, 'G'] = 'rare'
        reference.loc[[7, 8], 'G'] = 'rare'
        once.loc[7, 'Flag'] = 1
        x = {'name': 'X', 'kind': 'numeric'}
        for label, data, covariates in (
                ('one row in a category of its own', own, [x, {'name': 'G', 'kind': 'nominal', 'reference': 'a'}]),
                ('a reference category with two rows', reference, [x, {'name': 'G', 'kind': 'nominal', 'reference': 'rare'}]),
                ('a number that is 1 in one row and 0 in the others', once, [x, {'name': 'Flag', 'kind': 'numeric'}])):
            for method in ('linear_regression', 'logistic_regression'):
                with self.subTest(label, method=method):
                    result = self.interval_of(data, counterfactual_shares, method=method, covariates=covariates)
                    self.assertEqual(result['interval']['status'], 'available')
                    self.assertEqual(result['interval']['rejected_replicates']['failed_fits'], 0)
                    self.assertTrue(all(item['interval'] for item in result['quantities']))


# Method, rows, then intercept, effect and slope of the model that creates the event. The method's own model is
# right in all of them, so only the sampling is tested. Shares with the event without and with the treatment:
COVERAGE_CASES = {
    'linear, 3% and 23%': ('linear_regression', 300, .02, .2, .03),
    'linear, 57% and 97%': ('linear_regression', 300, .55, .4, .04),
    'logistic, 2% and 20%': ('logistic_regression', 300, -4, 2.5, .5),
    'logistic, 2% and 20%, 1,000 rows': ('logistic_regression', 1000, -4, 2.5, .5),
    'logistic, 80% and 98%': ('logistic_regression', 300, 1.5, 2.5, .5),
    'logistic, no effect': ('logistic_regression', 1000, -1, 0, .8),
    'weighting, 2% and 20%': ('propensity_score_weighting', 300, -4, 2.5, .5),
    'weighting, 2% and 20%, 1,000 rows': ('propensity_score_weighting', 1000, -4, 2.5, .5),
    'weighting, 80% and 98%': ('propensity_score_weighting', 300, 1.5, 2.5, .5),
    # The treatment lowers the share, and few controls are without the event: the upper ends of PN and PNS rest on them.
    'logistic, 98% and 80%': ('logistic_regression', 300, 4, -2.5, .5),
    'weighting, 98% and 80%': ('propensity_score_weighting', 300, 4, -2.5, .5),
    'weighting, 98% and 80%, 1,000 rows': ('propensity_score_weighting', 1000, 4, -2.5, .5),
}


def coverage(method, rows, base, effect, slope, datasets, seed=1):
    """Share of datasets with an interval, and how often it contains the true range and the true lower end."""
    rng, linear = np.random.default_rng(seed), method == 'linear_regression'

    def chance(z):
        return z if linear else 1 / (1 + np.exp(-z))

    def draw(n):
        x = rng.random(n) if linear else rng.normal(size=n)
        t = rng.random(n) < (.3 + .4 * x if linear else chance(.6 * x))
        return x, t, chance(base + slope * x), chance(base + effect + slope * x)
    _, t, without, with_ = draw(1_000_000)
    truth = ranges(Shares(with_[t].mean(), without[t].mean(), without[~t].mean(), with_[~t].mean(), t.mean()))
    shown, hits = [], {}
    for _ in range(datasets):
        x, t, without, with_ = draw(rows)
        frame = pd.DataFrame({'T': t.astype(int), 'Y': (rng.random(rows) < np.where(t, with_, without)).astype(int), 'X': x})
        for kind in ('range', 'value'):
            d = prepare(frame, validate_spec(spec(method=method, uncertainty='auto', monotonic_effect=kind == 'value')))
            result = probabilities_of_causation(d, counterfactual_shares, key)
            if result['status'] != 'available':
                continue
            shown.append(result['interval']['status'] == 'available')
            for item in result['quantities']:
                if item['interval'] and (kind == 'range' or result['single_values']):
                    low, high = truth[item['id']]
                    upper = high if kind == 'range' else low
                    hits.setdefault((item['id'], kind), []).append(
                        item['interval']['lower'] <= low + 1e-9 and upper <= item['interval']['upper'] + 1e-9)
    return float(np.mean(shown)), {name: float(np.mean(values)) for name, values in hits.items()}


@unittest.skipUnless(os.environ.get('AITIOLIN_COVERAGE_DATASETS'), 'Slow; set AITIOLIN_COVERAGE_DATASETS to run it.')
class CoverageTests(unittest.TestCase):
    def test_intervals_near_the_ends_of_the_scale(self):
        for name, case in COVERAGE_CASES.items():
            with self.subTest(name):
                shown, hits = coverage(*case, datasets=int(os.environ['AITIOLIN_COVERAGE_DATASETS']))
                print(f'{name}: interval shown {shown:.0%}', {' '.join(k): f'{v:.1%}' for k, v in hits.items()})
                # Below 95% where one group has only a handful of cases; the result then carries a note.
                self.assertGreater(min(hits.values()), .75)


class ChecksTests(unittest.TestCase):
    def test_the_other_methods_show_their_ranges(self):
        frame, _ = population(800)
        recorded = analyze(frame, DAG, spec())
        check = run_checks(frame, DAG, spec(), recorded)['checks'][0]
        rows = {row['method']: row.get('probabilities_of_causation') for row in check['estimates']}
        self.assertEqual({name for name, value in rows.items() if value}, set(METHODS))
        self.assertEqual(rows['logistic_regression'], {item['id']: [item['lower'], item['upper']]
                                                       for item in recorded['probabilities_of_causation']['quantities']})
        for method in METHODS:
            own = block(frame, method=method)
            self.assertEqual(rows[method]['PN'], [quantity(own, 'PN')['lower'], quantity(own, 'PN')['upper']])

    def test_not_for_a_numeric_outcome(self):
        frame, _ = population(800)
        frame['Y'] = frame['Y'] + frame['X']
        check = run_checks(frame, DAG, spec(outcome_kind='continuous', method='linear_regression'))['checks'][0]
        self.assertFalse(any('probabilities_of_causation' in row for row in check['estimates']))


if __name__ == '__main__':
    unittest.main()
