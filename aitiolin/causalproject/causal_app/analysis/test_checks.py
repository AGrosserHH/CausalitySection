"""Checks of a reviewed comparison. Pure functions: no Django, no network."""
import unittest
from unittest import mock

import numpy as np
import pandas as pd
import statsmodels.api as sm

from causal_app.analysis import checks
from causal_app.analysis.checks import AGREEMENT_LIMIT, PLACEBO_REPETITIONS, SIMULATION_ROW_LIMIT, run_checks
from causal_app.analysis.engine import AnalysisError, analyze, point_estimate, prepare, validate_spec

DAG = {'nodes': [{'name': v} for v in ['T', 'Y', 'X', 'Region', 'Dose', 'Event']],
       'edges': [{'source': a, 'target': b} for a, b in [('X', 'T'), ('X', 'Y'), ('T', 'Y'), ('Region', 'Y'), ('X', 'Dose'), ('Dose', 'Y'),
                                                         ('X', 'Event'), ('T', 'Event')]]}
DAG_NONE = {'nodes': [{'name': v} for v in ['T', 'Y']], 'edges': [{'source': 'T', 'target': 'Y'}]}


def data(n=1000, effect=2.0):
    r = np.random.default_rng(142)
    x = r.normal(size=n)
    t = r.binomial(1, 1 / (1 + np.exp(-.8 * x)))
    dose = x + r.normal(size=n)
    frame = pd.DataFrame({'X': x, 'T': t, 'Y': effect * t + 3 * x + r.normal(size=n), 'Region': r.choice(['A', 'B', 'C'], n), 'Dose': dose})
    frame['Event'] = r.binomial(1, 1 / (1 + np.exp(-(-.6 + .8 * effect / 2 * t + .3 * x))))
    return frame


def spec(**changes):
    s = {'treatment': 'T', 'outcome': 'Y', 'control_value': '0', 'treatment_value': '1',
         'covariates': [{'name': 'X', 'kind': 'numeric'}], 'reviewed': True, 'independent_units': True}
    s.update(changes)
    return s


def by_id(result):
    return {check['id']: check for check in result['checks']}


class OneDefinitionTests(unittest.TestCase):
    """The checks re-estimate with point_estimate(); it must be the number analyze() reports."""

    def test_point_estimate_is_the_number_the_comparison_reports(self):
        frame = data()
        both = [{'name': 'X', 'kind': 'numeric'}, {'name': 'Region', 'kind': 'nominal', 'reference': 'A'}]
        cases = [spec(estimand=target, method=method, covariates=both)
                 for method in ('linear_regression', 'propensity_score_weighting', 'propensity_score_matching')
                 for target in ('ATE', 'ATT', 'ATC')]
        cases += [spec(interactions=['X'], estimand='ATT'),
                  spec(method='descriptive_difference', covariates=[]),
                  spec(outcome='Event', outcome_kind='binary', event_value='1', method='logistic_regression', estimand='ATC', interactions=['X']),
                  spec(outcome='Event', outcome_kind='binary', event_value='1'),
                  spec(treatment='Dose', treatment_kind='continuous', control_value=-1, treatment_value=1.5)]
        for case in cases:
            with self.subTest(method=case.get('method', 'linear_regression'), estimand=case.get('estimand', 'ATE')):
                reported = analyze(frame, DAG, {**case, 'uncertainty': 'none'})['estimated_effect']
                self.assertEqual(point_estimate(prepare(frame, validate_spec(case))), reported)

    def test_checks_carry_the_definition_of_the_comparison_they_check(self):
        frame, s = data(), spec(estimand='ATT', method='propensity_score_weighting', name='Offer, treated customers')
        recorded = analyze(frame, DAG, s)
        result = run_checks(frame, DAG, s, recorded=recorded)
        self.assertEqual(result['specification'], recorded['specification'])
        self.assertEqual(result['estimated_effect'], recorded['estimated_effect'])
        self.assertEqual(result['analysis_rows_sha256'], recorded['analysis_rows_sha256'])
        self.assertEqual(result['sample'], recorded['sample'])
        self.assertEqual(result['target_population'], 'ATT')
        own = [entry for entry in by_id(result)['estimator_agreement']['estimates'] if entry['role'] == 'recorded']
        self.assertEqual([(entry['method'], entry['estimated_effect']) for entry in own],
                         [('propensity_score_weighting', recorded['estimated_effect'])])

    def test_a_result_that_cannot_be_reproduced_is_not_checked(self):
        frame, s = data(), spec()
        recorded = analyze(frame, DAG, s)
        for changed in ({'estimated_effect': recorded['estimated_effect'] + 1e-6}, {'analysis_rows_sha256': 'other rows'}):
            with self.assertRaises(AnalysisError) as raised:
                run_checks(frame, DAG, s, recorded={**recorded, **changed})
            self.assertEqual(raised.exception.code, 'not_reproduced')
        # Rows that were dropped since the comparison was recorded are noticed too.
        with self.assertRaises(AnalysisError) as raised:
            run_checks(frame.iloc[:-1], DAG, s, recorded=recorded)
        self.assertEqual(raised.exception.code, 'not_reproduced')

    def test_a_descriptive_difference_has_nothing_to_check(self):
        with self.assertRaises(AnalysisError) as raised:
            run_checks(data(), DAG, spec(method='descriptive_difference', covariates=[]))
        self.assertEqual(raised.exception.code, 'unsupported_configuration')

    def test_an_adjustment_set_the_graph_rejects_is_not_checked(self):
        with self.assertRaises(AnalysisError) as raised:
            run_checks(data(), DAG, spec(covariates=[]))
        self.assertEqual(raised.exception.code, 'not_identified')

    def test_the_same_comparison_gives_the_same_checks(self):
        frame, s = data(), spec(method='propensity_score_matching')
        self.assertEqual(run_checks(frame, DAG, s), run_checks(frame, DAG, s))

    def test_the_seed_of_the_comparison_draws_the_repetitions(self):
        frame = data()
        first, second = by_id(run_checks(frame, DAG, spec(seed=1))), by_id(run_checks(frame, DAG, spec(seed=2)))
        for name in ('placebo_treatment', 'random_covariate', 'data_subsample'):
            self.assertNotEqual(first[name]['summary'], second[name]['summary'], name)
        # Nothing is drawn for these two.
        self.assertEqual(first['estimator_agreement']['estimates'], second['estimator_agreement']['estimates'])
        self.assertEqual(first['unobserved_confounding']['robustness_value'], second['unobserved_confounding']['robustness_value'])


class CheckVerdictTests(unittest.TestCase):
    def test_a_clear_effect_passes_every_assessed_check(self):
        result = run_checks(data(), DAG, spec())
        found = by_id(result)
        self.assertEqual({name: check['status'] for name, check in found.items()},
                         {'estimator_agreement': 'no_flagged_problem', 'placebo_treatment': 'no_flagged_problem',
                          'random_covariate': 'no_flagged_problem', 'data_subsample': 'no_flagged_problem',
                          'unobserved_confounding': 'information'})
        self.assertEqual(result['flagged'], [])
        self.assertEqual(result['summary'], 'None of the 4 assessed checks flagged a problem.')
        placebo = found['placebo_treatment']
        self.assertEqual((placebo['repetitions'], placebo['successful'], placebo['as_extreme']), (PLACEBO_REPETITIONS, PLACEBO_REPETITIONS, 0))
        self.assertAlmostEqual(placebo['p_value'], 1 / (PLACEBO_REPETITIONS + 1))
        # Shuffled treatments scatter around zero, far from the estimate of about 2.
        self.assertLess(placebo['lower'], 0)
        self.assertGreater(placebo['upper'], 0)
        self.assertLess(placebo['upper'], 1)
        self.assertLess(found['random_covariate']['relative_change'], 0.01)
        self.assertEqual(found['data_subsample']['same_direction'], found['data_subsample']['successful'])

    def test_an_estimate_of_nothing_does_not_stand_out_from_shuffled_treatment(self):
        result = run_checks(data(effect=0.0), DAG, spec())
        found = by_id(result)
        self.assertLess(abs(result['estimated_effect']), 0.15)
        self.assertEqual(found['placebo_treatment']['status'], 'warning')
        self.assertGreater(found['placebo_treatment']['p_value'], 0.05)
        self.assertIn('does not stand out', found['placebo_treatment']['summary'])
        self.assertIn('placebo_treatment', result['flagged'])

    def test_a_direction_that_flips_on_subsets_is_flagged(self):
        found = by_id(run_checks(data(effect=0.0), DAG, spec()))
        subsets = found['data_subsample']
        self.assertEqual(subsets['status'], 'warning')
        self.assertLess(subsets['same_direction'], subsets['successful'])
        self.assertLess(subsets['minimum'], 0)
        self.assertGreater(subsets['maximum'], 0)
        self.assertIn('changed direction', subsets['summary'])

    def test_estimators_that_agree_are_not_flagged_and_all_are_listed(self):
        agreement = by_id(run_checks(data(), DAG, spec()))['estimator_agreement']
        self.assertEqual([(entry['method'], entry['role'], entry['status']) for entry in agreement['estimates']],
                         [('linear_regression', 'recorded', 'ok'), ('propensity_score_weighting', 'alternative', 'ok'),
                          ('propensity_score_matching', 'alternative', 'ok'), ('unadjusted', 'reference', 'ok')])
        self.assertLessEqual(agreement['relative_spread'], AGREEMENT_LIMIT)
        self.assertEqual(agreement['status'], 'no_flagged_problem')
        # The unadjusted difference is confounded by X here. It is listed for scale and kept out of the verdict.
        unadjusted = agreement['estimates'][-1]['estimated_effect']
        self.assertGreater(unadjusted, 3.5)
        adjusted = [entry['estimated_effect'] for entry in agreement['estimates'][:-1]]
        self.assertAlmostEqual(agreement['spread'], max(adjusted) - min(adjusted))

    def test_estimators_that_disagree_are_flagged_with_the_range(self):
        # The effect grows steeply with X and treatment follows X, so a regression without the
        # interaction and a weighting estimator average it over different people.
        frame = data()
        frame['Y'] = (.5 + 3 * frame.X) * frame['T'] + frame.X + np.random.default_rng(5).normal(size=len(frame))
        agreement = by_id(run_checks(frame, DAG, spec()))['estimator_agreement']
        self.assertEqual(agreement['status'], 'warning')
        self.assertGreater(agreement['relative_spread'], AGREEMENT_LIMIT)
        self.assertIn('differ by', agreement['summary'])
        self.assertIn('report the range', agreement['summary'])

    def test_a_binary_outcome_adds_the_logistic_regression(self):
        s = spec(outcome='Event', outcome_kind='binary', event_value='1', method='propensity_score_weighting')
        agreement = by_id(run_checks(data(), DAG, s))['estimator_agreement']
        self.assertEqual([entry['method'] for entry in agreement['estimates']],
                         ['linear_regression', 'logistic_regression', 'propensity_score_weighting', 'propensity_score_matching', 'unadjusted'])
        self.assertIn('percentage points', agreement['summary'])

    def test_matching_is_left_out_when_there_is_nothing_to_match_on(self):
        agreement = by_id(run_checks(data(), DAG_NONE, spec(covariates=[])))['estimator_agreement']
        matching = next(entry for entry in agreement['estimates'] if entry['method'] == 'propensity_score_matching')
        self.assertEqual((matching['status'], matching['estimated_effect']), ('not_applicable', None))
        # Without adjustment variables regression and weighting both equal the plain difference.
        self.assertAlmostEqual(agreement['relative_spread'], 0.0, places=9)

    def test_interactions_stay_with_the_estimators_that_model_the_outcome(self):
        agreement = by_id(run_checks(data(), DAG, spec(interactions=['X'])))['estimator_agreement']
        notes = {entry['method']: entry['note'] for entry in agreement['estimates']}
        self.assertEqual(notes['linear_regression'], '')
        self.assertIn('Without the treatment interactions', notes['propensity_score_weighting'])

    def test_a_continuous_treatment_has_one_estimator_and_says_so(self):
        s = spec(treatment='Dose', treatment_kind='continuous', control_value=-1, treatment_value=1.5)
        result = run_checks(data(), DAG, s)
        found = by_id(result)
        self.assertEqual([entry['method'] for entry in found['estimator_agreement']['estimates']], ['linear_regression', 'unadjusted'])
        self.assertEqual(found['estimator_agreement']['status'], 'unavailable')
        self.assertIn('Only one estimator fits', found['estimator_agreement']['summary'])
        # The other checks run on the dose contrast like on a two-group treatment.
        self.assertEqual(found['placebo_treatment']['successful'], PLACEBO_REPETITIONS)
        self.assertAlmostEqual(found['unobserved_confounding']['estimated_effect'], result['estimated_effect'], places=9)

    def test_an_estimator_that_fails_is_reported_and_not_counted(self):
        real = checks.point_estimate

        def failing(prepared):
            if prepared.spec['method'] == 'propensity_score_weighting':
                raise AnalysisError('Numerically extreme propensities; weighting stopped without silent clipping or trimming.', 'extreme_propensity')
            return real(prepared)

        with mock.patch.object(checks, 'point_estimate', failing):
            agreement = checks.estimator_agreement(prepare(data(), validate_spec(spec())), 2.0)
        weighting = next(entry for entry in agreement['estimates'] if entry['method'] == 'propensity_score_weighting')
        self.assertEqual(weighting['status'], 'error')
        self.assertIn('extreme propensities', weighting['note'])
        self.assertIn('1 estimator could not be run', agreement['summary'])
        self.assertIn('2 adjusted estimators', agreement['summary'])

    def test_an_estimator_that_breaks_unexpectedly_does_not_take_the_checks_down(self):
        real = checks.point_estimate

        def breaking(prepared):
            if prepared.spec['method'] == 'propensity_score_matching':
                raise ZeroDivisionError('Weights sum to zero, can\'t be normalized')
            return real(prepared)

        with mock.patch.object(checks, 'point_estimate', breaking):
            result = run_checks(data(), DAG, spec())
        agreement = by_id(result)['estimator_agreement']
        matching = next(entry for entry in agreement['estimates'] if entry['method'] == 'propensity_score_matching')
        self.assertEqual((matching['status'], matching['note']), ('error', 'This estimator could not be computed on these rows.'))
        self.assertEqual(agreement['status'], 'no_flagged_problem')
        self.assertEqual(len(result['checks']), 5)

    def test_effects_are_worded_in_the_units_of_the_comparison(self):
        show, span = checks._wording({'outcome_kind': 'continuous', 'units': 'euros'})
        # No exponent notation for an outcome in the thousands, and enough digits for a small one.
        self.assertEqual([show(value) for value in (15234.56, -2.03456, 0.012345, 123.456, 0.0)],
                         ['+15,235 euros', '-2.035 euros', '+0.01235 euros', '+123.5 euros', '0 euros'])
        self.assertEqual(span(-1200.4, 35000), 'from -1,200 to +35,000 euros')
        show, span = checks._wording({'outcome_kind': 'binary', 'units': 'ignored'})
        self.assertEqual((show(-0.2586), span(-0.05, 0.0378)), ('-25.86 percentage points', 'from -5.00 to +3.78 percentage points'))

    def test_repetitions_that_fail_are_counted_and_too_many_give_no_verdict(self):
        prepared = prepare(data(), validate_spec(spec()))
        real, calls = checks.point_estimate, {'made': 0}

        def every_fourth_fails(variant):
            calls['made'] += 1
            if calls['made'] % 4 == 0:
                raise AnalysisError('Outcome regression failed or separated. No descriptive fallback was substituted.', 'estimation_failed')
            return real(variant)

        with mock.patch.object(checks, 'point_estimate', every_fourth_fails):
            subsets = checks.data_subsample(prepared, 2.0, np.random.default_rng(1))
        self.assertEqual(subsets['status'], 'unavailable')
        self.assertEqual((subsets['repetitions'], subsets['successful']), (20, 15))
        self.assertIn('5 of 20 repetitions could not be estimated', subsets['summary'])

    def test_a_category_with_one_row_does_not_stop_the_repetitions(self):
        # One random subset in five lacks that row. The regressions refused such a subset as a rank-deficient design,
        # and the check gave no verdict. The linear one also failed for a few shuffles, by a division of 0 by 0.
        frame = data()
        frame.loc[5, 'Region'] = 'D'
        covariates = [{'name': 'X', 'kind': 'numeric'}, {'name': 'Region', 'kind': 'nominal', 'reference': 'A'}]
        event = {'outcome': 'Event', 'outcome_kind': 'binary', 'event_value': '1', 'method': 'logistic_regression'}
        for label, changes in (('linear', {}), ('logistic', event)):
            with self.subTest(label):
                result = by_id(run_checks(frame, DAG, spec(covariates=covariates, **changes)))
                self.assertEqual(result['data_subsample']['successful'], 20)
                self.assertEqual(result['placebo_treatment']['successful'], PLACEBO_REPETITIONS)

    def test_large_data_skips_the_checks_that_fit_again_many_times(self):
        found = by_id(run_checks(data(SIMULATION_ROW_LIMIT + 50), DAG, spec()))
        for name in ('placebo_treatment', 'random_covariate', 'data_subsample'):
            self.assertEqual(found[name]['status'], 'unavailable', name)
            self.assertIn('limited to 10,000 observations', found[name]['summary'])
        self.assertEqual(found['estimator_agreement']['status'], 'no_flagged_problem')
        self.assertEqual(found['unobserved_confounding']['status'], 'information')


class UnobservedConfounderTests(unittest.TestCase):
    """The sensitivity numbers against the algebra they come from."""

    def setUp(self):
        r = np.random.default_rng(7)
        n = 600
        self.x = r.normal(size=n)
        self.z = .6 * self.x + r.normal(size=n)  # the confounder that will be left out
        self.t = (r.normal(size=n) + .5 * self.x + .7 * self.z > 0).astype(float)
        self.y = 1.0 * self.t + .5 * self.x + .9 * self.z + r.normal(size=n)
        self.frame = pd.DataFrame({'T': self.t.astype(int), 'Y': self.y, 'X': self.x})
        self.dag = {'nodes': [{'name': v} for v in ['T', 'Y', 'X']],
                    'edges': [{'source': a, 'target': b} for a, b in [('X', 'T'), ('X', 'Y'), ('T', 'Y')]]}
        self.result = run_checks(self.frame, self.dag, spec())
        self.sensitivity = by_id(self.result)['unobserved_confounding']

    @staticmethod
    def rss(target, *columns):
        return sm.OLS(target, np.column_stack([np.ones(len(target)), *columns])).fit().ssr

    def test_the_bound_is_exact_for_a_confounder_that_was_left_out(self):
        with_z = sm.OLS(self.y, np.column_stack([np.ones(len(self.y)), self.t, self.x, self.z])).fit().params[1]
        change = abs(self.sensitivity['estimated_effect'] - with_z)
        self.assertGreater(change, 0.3)  # leaving Z out matters here
        r2_outcome = 1 - self.rss(self.y, self.t, self.x, self.z) / self.rss(self.y, self.t, self.x)
        r2_treatment = 1 - self.rss(self.t, self.x, self.z) / self.rss(self.t, self.x)
        bound = self.sensitivity['standard_error'] * np.sqrt(
            self.sensitivity['degrees_of_freedom'] * r2_outcome * r2_treatment / (1 - r2_treatment))
        self.assertAlmostEqual(change, bound, places=9)

    def test_the_robustness_value_is_the_strength_that_reaches_zero(self):
        s = self.sensitivity
        value = s['robustness_value']
        self.assertTrue(0 < value < 1)
        bias = s['standard_error'] * value * np.sqrt(s['degrees_of_freedom'] / (1 - value))
        self.assertAlmostEqual(bias, abs(s['estimated_effect']), places=9)
        # The treatment's own share of the outcome's remaining variance, computed the long way.
        long_way = 1 - self.rss(self.y, self.t, self.x) / self.rss(self.y, self.x)
        self.assertAlmostEqual(s['partial_r2_treatment_outcome'], long_way, places=9)

    def test_the_sweep_follows_the_bound_and_moves_toward_zero(self):
        s = self.sensitivity
        self.assertGreater(s['estimated_effect'], 0)
        previous = s['estimated_effect']
        for point in s['points']:
            strength = point['confounder_strength']
            self.assertAlmostEqual(point['bias'], s['standard_error'] * strength * np.sqrt(s['degrees_of_freedom'] / (1 - strength)), places=12)
            self.assertAlmostEqual(point['adjusted_effect'], s['estimated_effect'] - point['bias'], places=12)
            self.assertLess(point['adjusted_effect'], previous)
            previous = point['adjusted_effect']
        # A stronger confounder than the robustness value turns the sign, a weaker one does not.
        for point in s['points']:
            self.assertEqual(point['adjusted_effect'] > 0, point['confounder_strength'] < s['robustness_value'])

    def test_a_negative_estimate_moves_toward_zero_from_below(self):
        frame = self.frame.assign(Y=-self.frame.Y)
        s = by_id(run_checks(frame, self.dag, spec()))['unobserved_confounding']
        self.assertLess(s['estimated_effect'], 0)
        self.assertTrue(all(point['adjusted_effect'] > s['estimated_effect'] for point in s['points']))
        self.assertAlmostEqual(s['robustness_value'], self.sensitivity['robustness_value'], places=12)

    def test_it_is_the_recorded_estimate_for_a_plain_linear_regression(self):
        self.assertTrue(self.sensitivity['same_model_as_recorded'])
        self.assertAlmostEqual(self.sensitivity['estimated_effect'], self.result['estimated_effect'], places=9)
        self.assertNotIn('another model', self.sensitivity['detail'])

    def test_it_does_not_depend_on_the_units_of_a_variable(self):
        # On the values as they are, a timestamp left this check without its regression.
        frame, dose = data(), {'treatment': 'Dose', 'treatment_kind': 'continuous'}
        for label, plain, other, in_other_units in (
                ('adjustment variable', spec(), spec(), frame.assign(X=1.7e12 + 3e8 * frame.X)),
                ('dose', spec(control_value=-1, treatment_value=1.5, **dose), spec(control_value=-1e12, treatment_value=1.5e12, **dose),
                 frame.assign(Dose=1e12 * frame.Dose))):
            with self.subTest(label):
                expected = by_id(run_checks(frame, DAG, plain))['unobserved_confounding']
                found = by_id(run_checks(in_other_units, DAG, other))['unobserved_confounding']
                self.assertEqual(found['status'], 'information')
                for name in ('estimated_effect', 'standard_error', 'robustness_value', 'partial_r2_treatment_outcome', 't_value'):
                    self.assertAlmostEqual(found[name] / expected[name], 1, places=9)

    def test_it_says_so_when_the_comparison_uses_another_model(self):
        for changes in ({'method': 'propensity_score_matching'}, {'interactions': ['X']}):
            other = by_id(run_checks(self.frame, self.dag, spec(**changes)))['unobserved_confounding']
            self.assertFalse(other['same_model_as_recorded'])
            self.assertIn('another model', other['detail'])
            # Still the plain linear regression on the same rows.
            self.assertAlmostEqual(other['estimated_effect'], self.sensitivity['estimated_effect'], places=9)
            self.assertAlmostEqual(other['robustness_value'], self.sensitivity['robustness_value'], places=9)


class RobustnessValueNumericsTests(unittest.TestCase):
    """(sqrt(f^4 + 4 f^2) - f^2) / 2 loses everything to rounding once f^2 is large."""

    def test_it_equals_the_textbook_form_where_that_form_works(self):
        for f_squared in (1e-6, 1e-3, .3, 1.0, 50.0, 1e3):
            textbook = .5 * (np.sqrt(f_squared ** 2 + 4 * f_squared) - f_squared)
            self.assertAlmostEqual(checks._robustness_value(f_squared), textbook, places=9)

    def test_a_very_large_f_squared_gives_one_and_not_zero(self):
        self.assertEqual(.5 * (np.sqrt(1e17 ** 2 + 4 * 1e17) - 1e17), 0.0)  # what the textbook form returns
        for f_squared in (1e16, 1e17, 1e30, float('inf')):
            self.assertAlmostEqual(checks._robustness_value(f_squared), 1.0, places=6)
        self.assertEqual(checks._robustness_value(0.0), 0.0)

    def test_an_almost_exact_fit_reports_a_high_robustness_value_and_says_so(self):
        frame = data()
        frame['Y'] = 2 * frame['T'] + 3 * frame.X + 1e-9 * np.random.default_rng(5).normal(size=len(frame))
        s = by_id(run_checks(frame, DAG, spec()))['unobserved_confounding']
        self.assertGreater(s['t_value'], 1e9)
        self.assertGreater(s['robustness_value'], .999)  # was 0.0
        self.assertTrue(s['near_exact_fit'])
        self.assertIn('almost exactly', s['detail'])

    def test_ordinary_data_are_not_called_an_exact_fit(self):
        s = by_id(run_checks(data(), DAG, spec()))['unobserved_confounding']
        self.assertFalse(s['near_exact_fit'])
        self.assertNotIn('almost exactly', s['detail'])


class NearZeroTests(unittest.TestCase):
    """A share of the estimate says little when the estimate is close to zero."""

    @staticmethod
    def no_effect():
        r = np.random.default_rng(2)
        n = 4000
        x = r.normal(size=n)
        return pd.DataFrame({'X': x, 'T': r.binomial(1, .5, size=n), 'Y': 3 * x + r.normal(size=n)})

    def test_estimators_far_apart_as_a_share_but_within_one_standard_error_are_not_flagged(self):
        agreement = by_id(run_checks(self.no_effect(), DAG, spec()))['estimator_agreement']
        self.assertGreater(agreement['relative_spread'], AGREEMENT_LIMIT)
        self.assertLess(agreement['spread'], agreement['margin'])
        self.assertTrue(agreement['within_margin'])
        self.assertEqual(agreement['status'], 'no_flagged_problem')
        self.assertIn('smaller than one standard error', agreement['summary'])
        self.assertIn('differ by', agreement['summary'])  # the share is still stated

    def test_without_a_standard_error_the_share_alone_decides(self):
        frame, s = self.no_effect(), validate_spec(spec())
        agreement = checks.estimator_agreement(prepare(frame, s), analyze(frame, DAG, spec())['estimated_effect'])
        self.assertEqual(agreement['status'], 'warning')
        self.assertIsNone(agreement['margin'])
        self.assertFalse(agreement['within_margin'])

    def test_a_spread_beyond_one_standard_error_is_still_flagged_and_says_so(self):
        frame = data()
        frame['Y'] = (.5 + 3 * frame.X) * frame['T'] + frame.X + np.random.default_rng(5).normal(size=len(frame))
        agreement = by_id(run_checks(frame, DAG, spec()))['estimator_agreement']
        self.assertEqual(agreement['status'], 'warning')
        self.assertFalse(agreement['within_margin'])
        self.assertGreater(agreement['spread'], agreement['margin'])
        self.assertIn('larger than one standard error', agreement['summary'])

    def test_noise_that_moves_a_near_zero_estimate_by_less_than_its_standard_error_is_not_flagged(self):
        noise = by_id(run_checks(data(effect=0.0), DAG, spec()))['random_covariate']
        self.assertGreater(noise['relative_change'], AGREEMENT_LIMIT)
        self.assertLess(noise['largest_change'], noise['margin'])
        self.assertTrue(noise['within_margin'])
        self.assertEqual(noise['status'], 'no_flagged_problem')
        self.assertIn('smaller than one standard error', noise['summary'])

    def test_noise_that_moves_the_estimate_by_more_than_its_standard_error_is_still_flagged(self):
        noise = by_id(run_checks(data(effect=0.0), DAG, spec(method='propensity_score_matching')))['random_covariate']
        self.assertEqual(noise['status'], 'warning')
        self.assertFalse(noise['within_margin'])
        self.assertIn('larger than one standard error', noise['summary'])

    def test_the_standard_error_is_the_recorded_one_where_the_comparison_has_one(self):
        frame = data()
        recorded = analyze(frame, DAG, spec())
        agreement = by_id(run_checks(frame, DAG, spec(), recorded=recorded))['estimator_agreement']
        self.assertEqual(agreement['margin_source'], 'recorded_interval')
        self.assertAlmostEqual(agreement['margin'], recorded['confidence_interval']['standard_error'])
        # Matching records no interval: the linear regression on the same rows stands in.
        matching = spec(method='propensity_score_matching')
        recorded = analyze(frame, DAG, matching)
        self.assertNotEqual(recorded['confidence_interval']['status'], 'available')
        agreement = by_id(run_checks(frame, DAG, matching, recorded=recorded))['estimator_agreement']
        self.assertEqual(agreement['margin_source'], 'linear_regression')
        self.assertGreater(agreement['margin'], 0)
