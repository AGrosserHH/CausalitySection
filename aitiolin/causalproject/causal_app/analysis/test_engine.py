import copy
import unittest
from dataclasses import replace
import numpy as np
import pandas as pd
import statsmodels.api as sm
from causal_app.analysis.engine import (AnalysisError, analyze, counterfactual_shares, estimable, identify, inspect_columns, prepare,
                                        regression, validate_spec, weights)

DAG={'nodes':[{'name':v} for v in ['T','Y','X','Region']], 'edges':[{'source':a,'target':b} for a,b in [('X','T'),('X','Y'),('T','Y'),('Region','Y')]]}
# Region as the only confounder, and no confounder at all, for tests of a discrete or constant propensity score.
DAG_REGION={'nodes':[{'name':v} for v in ['T','Y','Region']],'edges':[{'source':a,'target':b} for a,b in [('Region','T'),('Region','Y'),('T','Y')]]}
DAG_NONE={'nodes':[{'name':v} for v in ['T','Y']],'edges':[{'source':'T','target':'Y'}]}
def data(n=1000):
    r=np.random.default_rng(142);x=r.normal(size=n);t=r.binomial(1,1/(1+np.exp(-.8*x)))
    return pd.DataFrame({'X':x,'T':t,'Y':2*t+3*x+r.normal(size=n),'Region':r.choice(['A','B','C'],n)})
def spec(**kw):
    s={'treatment':'T','outcome':'Y','control_value':'0','treatment_value':'1','covariates':[{'name':'X','kind':'numeric'}],'reviewed':True,'independent_units':True};s.update(kw);return s
class EngineTests(unittest.TestCase):
    def test_linear_effect_and_interval(self):
        a=analyze(data(),DAG,spec());self.assertAlmostEqual(a['estimated_effect'],2,delta=.15)
        self.assertLess(a['confidence_interval']['lower'],2);self.assertGreater(a['confidence_interval']['upper'],2)
    def test_reverse_comparison(self):
        a=analyze(data(),DAG,spec());b=analyze(data(),DAG,spec(control_value='1',treatment_value='0'))
        self.assertAlmostEqual(a['estimated_effect'],-b['estimated_effect'],places=8)
    def test_interactions_target_population(self):
        f=data();f['Y']=(1+f.X)*f['T']+f.X
        for target,expected in [('ATE',1+f.X.mean()),('ATT',1+f.loc[f['T']==1,'X'].mean()),('ATC',1+f.loc[f['T']==0,'X'].mean())]:
            a=analyze(f,DAG,spec(interactions=['X'],estimand=target));self.assertAlmostEqual(a['estimated_effect'],expected,places=8)
    def test_nominal_label_invariance(self):
        s=spec(covariates=[{'name':'X','kind':'numeric'},{'name':'Region','kind':'nominal','reference':'A'}]);f=data();a=analyze(f,DAG,s)
        f.Region=f.Region.map({'A':'z','B':'m','C':'a'});s['covariates'][1]['reference']='z';b=analyze(f,DAG,s)
        self.assertAlmostEqual(a['estimated_effect'],b['estimated_effect'],places=8);self.assertEqual(a['encoding'][1]['kind'],'one_hot')
    def test_binary_event_mapping(self):
        f=data();r=np.random.default_rng(21);f.Y=np.where(r.binomial(1,1/(1+np.exp(-(-.6+.8*f['T']+.3*f.X)))),'leave','stay')
        s=spec(method='logistic_regression',outcome_kind='binary',event_value='leave');a=analyze(f,DAG,s);b=analyze(f,DAG,{**s,'event_value':'stay'})
        self.assertGreater(a['estimated_effect'],0);self.assertAlmostEqual(a['estimated_effect'],-b['estimated_effect'],places=7)
        self.assertEqual(a['percentage_points'],a['estimated_effect']*100)
    def test_binary_logistic_interval(self):
        f=data();r=np.random.default_rng(27);f.Y=r.binomial(1,1/(1+np.exp(-(-1+.5*f['T']+.1*f.X))))
        a=analyze(f,DAG,spec(method='logistic_regression',outcome_kind='binary',event_value='1'));self.assertEqual(a['confidence_interval']['status'],'available')
    def test_no_silent_missing_imputation(self):
        f=data();f.loc[0,'Y']=np.nan
        with self.assertRaisesRegex(AnalysisError,'complete-case'):analyze(f,DAG,spec())
        self.assertEqual(analyze(f,DAG,spec(missing='complete_case'))['sample']['excluded_missing'],1)
    def test_bad_numeric_values_fail(self):
        f=data();f.X=f.X.astype(object);f.loc[0,'X']='bad'
        with self.assertRaisesRegex(AnalysisError,'nonnumeric'):analyze(f,DAG,spec())
    def test_other_treatment_levels_reported(self):
        f=data();f.loc[:19,'T']=2;self.assertEqual(analyze(f,DAG,spec())['sample']['excluded_other_treatment_levels'],20)
    def test_continuous_contrast(self):
        f=data();f['T']=np.linspace(10,100,len(f));f.Y=3*f['T']+f.X
        self.assertAlmostEqual(analyze(f,DAG,spec(treatment_kind='continuous',control_value=20,treatment_value=40))['estimated_effect'],60,places=7)
    def test_the_units_of_an_adjustment_variable_do_not_change_the_result(self):
        # A timestamp in seconds over a few days, or in milliseconds: on the values as they are, the regressions
        # refused it as a rank-deficient design, and milder cases cost the estimate digits.
        f=data();binary=f.assign(Y=(f.Y>f.Y.median()).astype(int))
        cases=[('linear',f,{}),('linear with interaction',f,{'interactions':['X'],'estimand':'ATT'}),
               ('logistic',binary,{'method':'logistic_regression','outcome_kind':'binary','event_value':'1'}),
               ('logistic with interaction',binary,{'method':'logistic_regression','outcome_kind':'binary','event_value':'1','interactions':['X']}),
               ('weighting',binary,{'method':'propensity_score_weighting','outcome_kind':'binary','event_value':'1','bootstrap_reps':50})]
        def numbers(frame,changes):
            a=analyze(frame,DAG,spec(**changes));p=a['probabilities_of_causation']
            return [a['estimated_effect'],a['confidence_interval']['lower'],a['confidence_interval']['upper'],
                    *(v for item in p.get('quantities',[]) for v in (item['lower'],item['upper']))]
        for label,frame,changes in cases:
            expected=numbers(frame,changes)
            for unit,values in (('seconds',1.7e9+3e5*frame.X),('milliseconds',1.7e12+3e8*frame.X),('a year',2020+3*frame.X),('billionths',frame.X/1e9)):
                with self.subTest(label,unit=unit):
                    np.testing.assert_allclose(numbers(frame.assign(X=values),changes),expected,rtol=1e-9,atol=1e-12)
    def test_the_units_of_a_dose_do_not_change_the_result(self):
        f=data();f['T']=np.linspace(10,100,len(f));f.Y=3*f['T']+f.X;s=dict(treatment_kind='continuous',interactions=['X'])
        expected=analyze(f,DAG,spec(control_value=20,treatment_value=40,**s))
        large=analyze(f.assign(T=f['T']*1e12),DAG,spec(control_value=20e12,treatment_value=40e12,**s))
        self.assertAlmostEqual(expected['estimated_effect'],60,places=7)
        for name in ('lower','upper'):self.assertAlmostEqual(large['confidence_interval'][name],expected['confidence_interval'][name],places=7)
        self.assertAlmostEqual(large['estimated_effect'],60,places=7)
    def test_a_variable_that_does_not_vary_beyond_rounding_is_still_refused(self):
        f=data();f['X']=5+1e-15*np.arange(len(f))%3
        with self.assertRaisesRegex(AnalysisError,'rank-deficient'):analyze(f,DAG,spec())
    def test_a_category_that_is_missing_in_some_rows_is_left_out_of_their_model(self):
        # A subgroup, a bootstrap sample or a random subset can lack a category. Its column is then 0 in every row, or,
        # if it is the reference category, the columns of the others add up to 1: the regressions refused both as a
        # rank-deficient design. The model there has one category less, as if those rows had been prepared on their own.
        f=data();f['Region']=np.random.default_rng(5).choice(['A','B','C','D'],len(f));f['Half']=(f.X>0).astype(int)
        f['Event']=(f.Y>f.Y.median()).astype(int);numeric=[{'name':'X','kind':'numeric'},{'name':'Half','kind':'numeric'}]
        region=lambda reference:[{'name':'Region','kind':'nominal','reference':reference}]
        def numbers(frame,covariates,rows=None,**changes):
            d=prepare(frame,validate_spec(spec(covariates=covariates,**changes)))
            if rows is not None:
                self.assertIs(estimable(d),d)  # on all rows there is nothing to leave out
                d=replace(d,t=d.t[rows],y=d.y[rows],x=d.x[rows],target=np.ones(int(rows.sum()),bool))
            effect,interval,_=regression(d)
            return [effect,interval['lower'],interval['upper'],*(counterfactual_shares(d) if d.spec['outcome_kind']=='binary' else ())]
        event={'outcome':'Event','outcome_kind':'binary','event_value':'1'}
        models=[('linear',{}),('linear with interaction',{'interactions':['Region']}),('linear, yes or no',event),
                ('logistic',{**event,'method':'logistic_regression'}),('logistic with interaction',{**event,'method':'logistic_regression','interactions':['Region']})]
        for label,rows,alone in (('without the reference category',f.Region!='A',numeric+region('B')),
                                 ('without another category',f.Region!='C',numeric+region('A')),
                                 ('a number that is the same in every row',f.X>0,numeric[:1]+region('A'))):
            for model,changes in models:
                with self.subTest(label,model=model):
                    part=numbers(f,numeric+region('A'),rows.to_numpy(),**changes)
                    np.testing.assert_allclose(part,numbers(f[rows].reset_index(drop=True),alone,**changes),rtol=1e-9,atol=1e-12)
    def test_the_only_row_of_a_category_gives_the_same_result_in_every_row_order(self):
        # A coefficient of its own fits that row exactly: leverage 1 and no residual, so HC3 divided 0 by 0. Rounding
        # decided whether the division failed, and the same rows gave a result in one order and an error in another.
        f=data();f.loc[5,'Region']='D';s=spec(covariates=[{'name':'X','kind':'numeric'},{'name':'Region','kind':'nominal','reference':'A'}])
        numbers=lambda a:[a['estimated_effect'],a['confidence_interval']['lower'],a['confidence_interval']['upper']]
        expected=numbers(analyze(f.drop(index=5),DAG,s))  # that row says nothing about the other coefficients
        for seed in (*range(20),161):  # in order 161 the division failed where this test was written
            with self.subTest(order=seed):
                np.testing.assert_allclose(numbers(analyze(f.sample(frac=1,random_state=seed),DAG,s)),expected,rtol=1e-9)
    def test_the_interval_of_the_linear_regression_is_hc3_with_a_t_reference(self):
        f=data();interval=analyze(f,DAG,spec())['confidence_interval']
        fit=sm.OLS(f.Y,sm.add_constant(f[['T','X']])).fit(cov_type='HC3',use_t=True)
        np.testing.assert_allclose([interval['lower'],interval['upper'],interval['standard_error']],[*fit.conf_int().loc['T'],fit.bse['T']],rtol=1e-9)
    def test_continuous_att_rejected(self):
        with self.assertRaises(AnalysisError):validate_spec(spec(treatment_kind='continuous',estimand='ATT'))
    def test_dose_extrapolation_rejected(self):
        with self.assertRaises(AnalysisError):analyze(data(),DAG,spec(treatment_kind='continuous',control_value=-1,treatment_value=4))
    def test_unknown_method_rejected(self):
        with self.assertRaises(AnalysisError):validate_spec(spec(method='magic'))
    def test_review_required(self):
        with self.assertRaises(AnalysisError):validate_spec(spec(reviewed=False))
    def test_independence_confirmation(self):
        with self.assertRaises(AnalysisError):validate_spec(spec(independent_units=False))
    def test_weight_formulas(self):
        t=np.array([1.,0.]);p=np.array([.2,.8])
        a,b=weights(t,p,'ATT');np.testing.assert_allclose(a,[1,0]);np.testing.assert_allclose(b,[0,4])
        a,b=weights(t,p,'ATC');np.testing.assert_allclose(a,[4,0]);np.testing.assert_allclose(b,[0,1])
    def test_weighting_effect_and_balance(self):
        a=analyze(data(1500),DAG,spec(method='propensity_score_weighting',uncertainty='none'))
        self.assertAlmostEqual(a['estimated_effect'],2,delta=.35);row=a['diagnostics']['balance'][0]
        self.assertLess(abs(row['smd_after']),abs(row['smd_before']));self.assertGreater(a['diagnostics']['weights']['treated_ess'],0)
    def test_matching_interval_explicitly_unavailable(self):
        a=analyze(data(),DAG,spec(method='propensity_score_matching'))
        self.assertAlmostEqual(a['estimated_effect'],2,delta=.5);self.assertEqual(a['confidence_interval']['status'],'unavailable')
        self.assertIn('bootstrap',a['confidence_interval']['reason'])
    def test_matching_all_targets(self):
        for target in ['ATE','ATT','ATC']:self.assertEqual(analyze(data(),DAG,spec(method='propensity_score_matching',estimand=target))['target_population'],target)
    def test_matching_does_not_depend_on_row_order(self):
        # A discrete propensity score: with Region alone only three scores exist, so nearly every
        # match is a tie. Picking one tied observation let the row order decide the estimate.
        f=data();s=spec(method='propensity_score_matching',covariates=[{'name':'Region','kind':'nominal','reference':'A'}])
        reference=analyze(f,DAG_REGION,s)
        for seed in (4,8,15):
            shuffled=f.sample(frac=1,random_state=seed).reset_index(drop=True)
            self.assertAlmostEqual(analyze(shuffled,DAG_REGION,s)['estimated_effect'],reference['estimated_effect'],places=9)
        details=reference['method_details'];self.assertEqual(details['distinct_propensity_scores'],3)
        self.assertEqual(details['matches_with_ties'],details['matches_made'])
        self.assertTrue(any('ties' in w for w in reference['warnings']))
    def test_tied_matching_compares_within_groups_of_equal_score(self):
        # Sharing every tie equally is exact stratification on the score: here, on Region.
        f=data();s=spec(method='propensity_score_matching',covariates=[{'name':'Region','kind':'nominal','reference':'A'}])
        by_region=f.groupby('Region').apply(lambda g:g.loc[g['T']==1,'Y'].mean()-g.loc[g['T']==0,'Y'].mean(),include_groups=False)
        expected=float((by_region*f.groupby('Region').size()/len(f)).sum())
        self.assertAlmostEqual(analyze(f,DAG_REGION,s)['estimated_effect'],expected,places=9)
    def test_matching_with_continuous_scores_reports_the_controls_used(self):
        a=analyze(data(),DAG,spec(method='propensity_score_matching',estimand='ATT'))
        details=a['method_details'];self.assertEqual(details['matches_with_ties'],0)
        self.assertEqual(details['matches_made'],a['sample']['treated'])
        self.assertLessEqual(details['controls_used_as_matches'],details['controls_available'])
        self.assertNotIn('treated_used_as_matches',details)
    def test_matching_without_adjustment_variables_is_rejected(self):
        with self.assertRaisesRegex(AnalysisError,'nothing to match on') as caught:
            analyze(data(),DAG_NONE,spec(method='propensity_score_matching',covariates=[]))
        self.assertEqual(caught.exception.code,'unsupported_configuration')
        # Weighting without adjustment variables is allowed, and says what it then is.
        a=analyze(data(),DAG_NONE,spec(method='propensity_score_weighting',covariates=[],uncertainty='none'))
        b=analyze(data(),DAG_NONE,spec(method='descriptive_difference',covariates=[]))
        self.assertAlmostEqual(a['estimated_effect'],b['estimated_effect'],places=9)
        self.assertTrue(any('unadjusted difference' in w for w in a['warnings']))
    def test_poor_overlap_despite_treatment_variation(self):
        f=data();f['T']=(f.X>0).astype(int);a=analyze(f,DAG,spec())
        self.assertEqual(a['diagnostics']['status'],'warning');self.assertGreater(a['diagnostics']['outside_common_range_fraction'],.9)
    def test_bootstrap_repeatability(self):
        s=spec(method='propensity_score_weighting',bootstrap_reps=50);a=analyze(data(250),DAG,s);b=analyze(data(250),DAG,s)
        self.assertEqual(a['confidence_interval'],b['confidence_interval']);self.assertEqual(a['confidence_interval']['successful_replicates'],50)
    def test_descriptive_result_not_identified(self):
        a=analyze(data(),DAG,spec(method='descriptive_difference',covariates=[]));self.assertEqual(a['analysis_kind'],'descriptive');self.assertFalse(a['identification']['identified_under_graph'])
    def test_unblocked_confounder_rejected(self):
        with self.assertRaisesRegex(AnalysisError,'backdoor'):analyze(data(),DAG,spec(covariates=[]))
    def test_mediator_rejected(self):
        d=copy.deepcopy(DAG);d['edges'].append({'source':'T','target':'Region'})
        with self.assertRaisesRegex(AnalysisError,'descendants'):identify(d,'T','Y',['X','Region'])
    def test_collider_conditioning_opens_path(self):
        d={'nodes':[{'name':n} for n in ['T','Y','A','B','C']],'edges':[{'source':a,'target':b} for a,b in [('A','T'),('A','C'),('B','C'),('B','Y'),('T','Y')]]}
        identify(d,'T','Y',[])
        with self.assertRaises(AnalysisError):identify(d,'T','Y',['C'])
    def test_cycles_rejected(self):
        d=copy.deepcopy(DAG);d['edges'].append({'source':'Y','target':'T'})
        with self.assertRaises(AnalysisError):identify(d,'T','Y',['X'])
    def test_singular_design_no_fallback(self):
        f=data();f.Region=f.X
        with self.assertRaisesRegex(AnalysisError,'rank-deficient'):analyze(f,DAG,spec(covariates=[{'name':'X','kind':'numeric'},{'name':'Region','kind':'numeric'}]))
    def test_profile_does_not_encode_or_mutate(self):
        f=data();old=f.copy();cols=inspect_columns(f);self.assertEqual(next(c for c in cols if c['name']=='Region')['suggested_kind'],'nominal');pd.testing.assert_frame_equal(f,old)
    def test_seed_bounds(self):
        for value in [True,-1,1.5,2**32]:
            with self.assertRaises(AnalysisError):validate_spec(spec(seed=value))
    def test_three_outcome_classes_not_binary(self):
        f=data();f.Y=np.arange(len(f))%3
        with self.assertRaisesRegex(AnalysisError,'exactly two'):analyze(f,DAG,spec(outcome_kind='binary',event_value=1))
if __name__=='__main__':unittest.main()
