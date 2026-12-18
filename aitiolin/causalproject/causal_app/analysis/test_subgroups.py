"""The subgroup check behind single values of PN, PS and PNS. Pure functions: no Django, no network."""
import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from causal_app.analysis import subgroups
from causal_app.analysis.engine import AnalysisError, analyze, prepare, validate_spec
from causal_app.analysis.subgroups import defined_subgroups

NAMES = ('Age', 'Region', 'Member')
DAG = {'nodes': [{'name': v} for v in ('T', 'Y', *NAMES)],
       'edges': [{'source': v, 'target': 'Y'} for v in ('T', *NAMES)] + [{'source': 'Age', 'target': 'T'}]}
COVARIATES = [{'name': 'Age', 'kind': 'numeric'}, {'name': 'Region', 'kind': 'nominal', 'reference': 'North'}, {'name': 'Member', 'kind': 'numeric'}]


def spec(**changes):
    s = {'treatment': 'T', 'outcome': 'Y', 'control_value': '0', 'treatment_value': '1', 'outcome_kind': 'binary', 'event_value': '1',
         'method': 'logistic_regression', 'covariates': COVARIATES, 'reviewed': True, 'independent_units': True, 'subgroups': list(NAMES)}
    s.update(changes)
    return s


def data(rows=2000, for_members=.25, seed=3):
    """The treatment adds 25 points to the chance of the event, for members `for_members`."""
    rng = np.random.default_rng(seed)
    age, member = rng.integers(20, 80, rows), rng.integers(0, 2, rows)
    t = rng.random(rows) < 1 / (1 + np.exp(-(age - 50) / 30))
    chance = .35 + (age - 50) / 600 + t * np.where(member == 1, for_members, .25)
    return pd.DataFrame({'T': t.astype(int), 'Y': (rng.random(rows) < chance).astype(int), 'Age': age,
                         'Region': rng.choice(['North', 'South', 'West'], rows), 'Member': member})


def block(frame, **changes):
    return analyze(frame, DAG, spec(**changes))['probabilities_of_causation']


def readings(check):
    return {row['label']: row['reading'] for row in check['subgroups']}


class DefinitionTests(unittest.TestCase):
    def labels(self, frame, name):
        groups = defined_subgroups(prepare(frame, validate_spec(spec(subgroups=[name]))))
        # Every row belongs to exactly one subgroup of a variable.
        self.assertTrue((np.sum([rows for _variable, _label, rows in groups], axis=0) == 1).all())
        return [(label, int(rows.sum())) for _variable, label, rows in groups]

    def test_each_category_is_a_subgroup_also_the_reference(self):
        frame = data()
        counts = frame['Region'].value_counts()
        self.assertEqual(self.labels(frame, 'Region'), [(f'Region = {level}', counts[level]) for level in ('North', 'South', 'West')])

    def test_a_number_is_split_at_the_median(self):
        frame = data()
        middle = frame['Age'].median()
        self.assertEqual(self.labels(frame, 'Age'), [(f'Age up to {middle:g}', (frame['Age'] <= middle).sum()),
                                                     (f'Age above {middle:g}', (frame['Age'] > middle).sum())])

    def test_a_number_with_two_values_gives_those(self):
        frame = data()
        self.assertEqual([label for label, _ in self.labels(frame, 'Member')], ['Member = 0', 'Member = 1'])

    def test_a_median_that_is_the_largest_value_leaves_no_empty_half(self):
        frame = data()
        frame['Age'] = np.where(frame['Age'] < 40, frame['Age'], 99)
        self.assertEqual([label for label, _ in self.labels(frame, 'Age')], ['Age below 99', 'Age = 99'])

    def test_a_median_that_is_the_smallest_value_is_named_as_that_value(self):
        frame = data()
        frame['Age'] = np.where(frame['Age'] < 60, 0, frame['Age'])
        self.assertEqual(self.labels(frame, 'Age'), [('Age = 0', (frame['Age'] == 0).sum()), ('Age above 0', (frame['Age'] > 0).sum())])

    def test_a_label_keeps_the_digits_that_name_its_rows(self):
        # With four decimals these read "up to 0" and "above 0", or "up to -0".
        frame = data()
        for label, values in (('a rate', frame['Age'] / 1e6), ('around zero', (frame['Age'] - 50.5) / 1e7), ('large', frame['Age'] * 1e9 + .25)):
            with self.subTest(label):
                (lower, count), (upper, _) = self.labels(frame.assign(Age=values), 'Age')
                shown = lower.removeprefix('Age up to ')
                self.assertEqual(upper, f'Age above {shown}')
                self.assertEqual(int((values <= float(shown)).sum()), count)
                self.assertEqual(count, (values <= values.median()).sum())
                self.assertNotIn('e', shown)
                self.assertNotEqual(float(shown), 0)

    def test_two_close_values_keep_different_labels(self):
        frame = data()
        for values, labels in (((1 + frame['Member']) / 1e7, ['Member = 0.0000001', 'Member = 0.0000002']),
                               (1 + frame['Member'] / 1e7, ['Member = 1', 'Member = 1.0000001']),
                               (frame['Member'] / 3, ['Member = 0', 'Member = 0.3333'])):
            self.assertEqual([label for label, _ in self.labels(frame.assign(Member=values), 'Member')], labels)


class CheckTests(unittest.TestCase):
    def test_an_opposite_effect_behind_a_positive_average_is_found(self):
        frame = data(for_members=-.2)
        result = analyze(frame, DAG, spec(monotonic_effect=True))
        self.assertGreater(result['estimated_effect'], 0)
        causation = result['probabilities_of_causation']
        check = causation['subgroup_check']
        self.assertEqual(check['status'], 'contradicted')
        self.assertEqual([label for label, reading in readings(check).items() if reading == 'contradicts'], ['Member = 1'])
        self.assertIn('in 1 of 7 subgroups: Member = 1.', check['summary'])
        # The assumption is refused, as it is when the average itself contradicts it.
        self.assertFalse(causation['single_values'])
        self.assertEqual([item['value'] for item in causation['quantities']], [None] * 3)
        self.assertTrue(any('at least one of your subgroups' in note for note in causation['notes']))
        # Without the check nothing would have told the reader.
        self.assertTrue(block(frame, monotonic_effect=True, subgroups=[])['single_values'])

    def test_no_contradiction_is_not_a_confirmation(self):
        causation = block(data(), monotonic_effect=True)
        check = causation['subgroup_check']
        self.assertEqual((check['status'], set(readings(check).values())), ('not_contradicted', {'not_lower'}))
        self.assertIn('This does not confirm the assumption', check['summary'])
        self.assertTrue(causation['single_values'])

    def test_it_is_shown_without_the_assumption_and_changes_no_number(self):
        frame = data(for_members=-.2)
        with_check, without = block(frame), block(frame, subgroups=[])
        self.assertEqual(with_check['subgroup_check']['status'], 'contradicted')
        self.assertEqual(with_check['notes'], without['notes'])
        self.assertIsNone(without['subgroup_check'])
        self.assertEqual(with_check['quantities'], without['quantities'])

    def test_each_effect_is_the_comparison_on_those_rows(self):
        frame = data()
        members = frame[frame['Member'] == 1].reset_index(drop=True)
        others = [c for c in COVARIATES if c['name'] != 'Member']
        for method in ('linear_regression', 'logistic_regression', 'propensity_score_weighting', 'propensity_score_matching'):
            with self.subTest(method):
                # The target population of the comparison does not matter: the check is about everyone in the subgroup.
                check = block(frame, method=method, estimand='ATT', subgroups=['Member'], bootstrap_reps=50)['subgroup_check']
                alone = analyze(members, DAG, spec(method=method, covariates=others, subgroups=[], bootstrap_reps=50))
                self.assertAlmostEqual(check['subgroups'][1]['effect'], alone['estimated_effect'], places=8)
                self.assertEqual(check['subgroups'][1]['observations'], len(members))

    def test_a_subgroup_without_the_reference_category_of_another_variable_is_assessed(self):
        # No member lives in the reference region. Among the members the columns of the other regions then add up to 1
        # like the constant, and the regressions refused the subgroup as a rank-deficient design.
        frame = data()
        frame.loc[(frame['Member'] == 1) & (frame['Region'] == 'North'), 'Region'] = 'South'
        members = frame[frame['Member'] == 1].reset_index(drop=True)
        others = [{'name': 'Age', 'kind': 'numeric'}, {'name': 'Region', 'kind': 'nominal', 'reference': 'South'}]
        for method in ('linear_regression', 'logistic_regression'):
            with self.subTest(method):
                row = block(frame, method=method, subgroups=['Member'])['subgroup_check']['subgroups'][1]
                alone = analyze(members, DAG, spec(method=method, covariates=others, subgroups=[]))
                self.assertEqual((row['label'], row['reading'], row['note']), ('Member = 1', 'not_lower', ''))
                self.assertAlmostEqual(row['effect'], alone['estimated_effect'], places=8)

    def test_intervals_are_widened_for_the_number_of_subgroups(self):
        frame = data()

        def width(**changes):
            row = next(r for r in block(frame, **changes)['subgroup_check']['subgroups'] if r['label'] == 'Member = 1')
            return row['interval']['upper'] - row['interval']['lower']
        for method in ('logistic_regression', 'propensity_score_weighting'):
            with self.subTest(method):
                two, seven = width(method=method, subgroups=['Member']), width(method=method)
                # Normal quantiles for 1 - .05/2 and 1 - .05/7, two-sided.
                self.assertAlmostEqual(seven / two, 2.6901 / 2.2414, places=3)

    def test_few_cases_are_no_contradiction(self):
        # 2% have the event and 40 of 1,000 are treated: none among them is what chance gives, not prevention.
        rng = np.random.default_rng(1)
        frame = data(1000)
        frame['T'] = (np.arange(1000) < 40).astype(int)
        frame['Y'] = 0
        frame.loc[rng.choice(np.arange(40, 1000), 20, replace=False), 'Y'] = 1
        for method in ('linear_regression', 'propensity_score_weighting'):
            with self.subTest(method):
                check = block(frame, method=method)['subgroup_check']
                self.assertEqual((check['status'], set(readings(check).values())), ('not_assessed', {'not_assessed'}))
                self.assertEqual(check['summary'], 'No subgroup could be assessed.')
                self.assertIn('Too few cases to tell an effect from chance', check['subgroups'][0]['note'])

    def test_the_note_on_few_cases_does_not_round_up_to_what_is_needed(self):
        # 39 observations in the smaller group and a quarter with the event: 9.75 expected. It read "about 10 of them
        # would be expected ... At least 10 are needed."
        events = (np.arange(200) % 4 == 0).astype(float)
        note = lambda treated: subgroups._too_small(SimpleNamespace(t=np.r_[np.ones(treated), np.zeros(200 - treated)], y=events))
        self.assertIn('about 9.7 of them would be expected with the event', note(39))
        self.assertIn('At least 10 are needed.', note(39))
        self.assertIn('about 9 of them', note(36))
        self.assertEqual(note(40), '')

    def test_one_small_subgroup_does_not_stop_the_others(self):
        frame = data()
        frame.loc[frame.index[:15], 'Region'] = 'Island'
        check = block(frame)['subgroup_check']
        self.assertEqual(readings(check)['Region = Island'], 'not_assessed')
        self.assertEqual(check['status'], 'not_contradicted')
        self.assertIn('Not assessed: 1 of 8 subgroups.', check['summary'])

    def test_without_an_interval_nothing_is_claimed(self):
        frame = data(for_members=-.2)
        for changes, reason in (({'method': 'propensity_score_matching'}, 'Matching has no interval'), ({'uncertainty': 'none'}, 'No interval was requested')):
            with self.subTest(reason):
                causation = block(frame, monotonic_effect=True, **changes)
                check = causation['subgroup_check']
                self.assertEqual(check['status'], 'not_assessed')
                self.assertTrue(all(reason in row['note'] and row['effect'] is not None for row in check['subgroups']))
                self.assertTrue(causation['single_values'])

    def test_too_many_subgroups_are_refused_without_losing_the_result(self):
        frame = data()
        frame['Region'] = [f'R{i % 25:02d}' for i in range(len(frame))]
        covariates = [COVARIATES[0], {'name': 'Region', 'kind': 'nominal', 'reference': 'R00'}]
        causation = block(frame, covariates=covariates, subgroups=['Region'])
        self.assertEqual(causation['status'], 'available')
        self.assertEqual(causation['subgroup_check']['status'], 'not_assessed')
        self.assertIn('form 25 subgroups; at most 20', causation['subgroup_check']['summary'])


class SpecificationTests(unittest.TestCase):
    def test_recorded_only_when_selected(self):
        self.assertEqual(validate_spec(spec())['subgroups'], list(NAMES))
        self.assertNotIn('subgroups', validate_spec(spec(subgroups=[])))

    def test_only_adjustment_variables_of_a_fitting_comparison(self):
        # Adjustment variables are the ones the graph check has passed: nothing the treatment changes itself.
        for wrong in ('Age', ['Unknown'], ['T'], ['Age', 'Age'], [1], None):
            with self.subTest(wrong), self.assertRaises(AnalysisError):
                validate_spec(spec(subgroups=wrong))
        for changes in ({'outcome_kind': 'continuous', 'method': 'linear_regression'}, {'method': 'descriptive_difference', 'covariates': []}):
            with self.subTest(changes), self.assertRaises(AnalysisError) as caught:
                validate_spec(spec(**changes))
            self.assertEqual(caught.exception.code, 'unsupported_configuration')


if __name__ == '__main__':
    unittest.main()
