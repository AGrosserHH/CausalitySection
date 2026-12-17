"""Real Django integration tests for reviewed comparisons (no mocked treatment-effect calculator).
Requires the complete installed upstream repository, its dependencies and the workspace migration.
"""
import io,json,shutil,tempfile,uuid
from pathlib import Path
from django.conf import settings
from django.test import TestCase,override_settings
from rest_framework.test import APIClient
from causal_app.models import CausalGraph
from causal_app.workspace.models import RunRecord

class AnalysisApiTests(TestCase):
    def setUp(self):
        self.media=tempfile.mkdtemp(prefix='aitiolin-analysis-')
        self.override=override_settings(MEDIA_ROOT=self.media,OPENAI_API_KEY='',OPENAI_BASE_URL='https://api.openai.com/v1')
        self.override.enable();self.addCleanup(self.override.disable);self.addCleanup(shutil.rmtree,self.media,True)
        self.client=APIClient();self.client.credentials(HTTP_X_AITIOLIN_SESSION='ef'*32,HTTP_X_AITIOLIN_SEED='42')
        r=self.client.post('/api/analysis/examples/randomized/load/',{},format='json');self.assertEqual(r.status_code,200,r.content);self.loaded=r.json();self.graph_id=self.loaded['graph_id']
    def configuration(self):
        return {'name':'Campaign A','treatment':'Campaign','outcome':'Purchase','treatment_kind':'categorical','outcome_kind':'binary',
                'control_value':'0','treatment_value':'1','event_value':'1','estimand':'ATE','method':'logistic_regression',
                'covariates':[{'name':'PriorActivity','kind':'numeric'},{'name':'Channel','kind':'nominal','reference':'A'}],
                'reviewed':True,'independent_units':True,'seed':42}
    def run_comparison(self,spec=None,graph_id=None):
        gid=graph_id or self.graph_id;state=self.client.get('/api/analysis/schema/',{'graph_id':gid,'treatment':'Campaign'})
        self.assertEqual(state.status_code,200,state.content)
        return self.client.post('/api/analysis/estimate/',{'graph_id':gid,'state_id':state.json()['state_id'],'specification':spec or self.configuration()},format='json')
    def test_real_logistic_estimate_and_export(self):
        r=self.run_comparison();self.assertEqual(r.status_code,200,r.content);self.assertAlmostEqual(r.json()['estimated_effect'],.08,delta=.06)
        b=self.client.get(f"/api/workspace/runs/{r.json()['run_id']}/bundle/?file_format=json")
        self.assertEqual(b.status_code,200,b.content);self.assertFalse(b.json()['raw_data_included']);self.assertEqual(b.json()['p1']['specification']['estimand'],'ATE')
    def test_other_session_cannot_estimate(self):
        other=APIClient();other.credentials(HTTP_X_AITIOLIN_SESSION='ac'*32)
        self.assertEqual(other.get('/api/analysis/schema/',{'graph_id':self.graph_id}).status_code,404)
    def test_review_required(self):
        r=self.run_comparison({**self.configuration(),'reviewed':False});self.assertEqual(r.status_code,400)
    def test_stale_state_rejected(self):
        r=self.client.post('/api/analysis/estimate/',{'graph_id':self.graph_id,'state_id':'stale','specification':self.configuration()},format='json')
        self.assertEqual(r.status_code,409);self.assertEqual(r.json()['code'],'stale_state')
    def test_restore_into_new_graph_without_estimation(self):
        r=self.run_comparison();self.assertEqual(r.status_code,200,r.content)
        bundle=self.client.get(f"/api/workspace/runs/{r.json()['run_id']}/bundle/?file_format=zip").content
        def file():
            f=io.BytesIO(bundle);f.name='analysis.zip';return f
        n=CausalGraph.objects.count();preview=self.client.post('/api/analysis/bundles/preview/',{'graph_id':self.graph_id,'bundle':file()},format='multipart')
        self.assertEqual(preview.status_code,200,preview.content);self.assertEqual(CausalGraph.objects.count(),n)
        total=RunRecord.objects.count();restored=self.client.post('/api/analysis/bundles/restore/',{'graph_id':self.graph_id,'bundle':file(),'confirmed':'true','approval_digest':preview.json()['approval_digest']},format='multipart')
        self.assertEqual(restored.status_code,200,restored.content);self.assertNotEqual(restored.json()['graph_id'],self.graph_id);self.assertEqual(RunRecord.objects.count(),total)
    def test_probabilities_of_causation_are_recorded_exported_and_restored(self):
        r=self.run_comparison({**self.configuration(),'monotonic_effect':True,'subgroups':['Channel'],'bootstrap_reps':60});self.assertEqual(r.status_code,200,r.content)
        block=r.json()['probabilities_of_causation'];self.assertEqual(block['status'],'available');self.assertTrue(block['monotonic_effect_assumed'])
        self.assertEqual([q['id'] for q in block['quantities']],['PN','PS','PNS'])
        self.assertEqual(block['subgroup_check']['variables'],['Channel']);self.assertIn('Channel = A',[s['label'] for s in block['subgroup_check']['subgroups']])
        self.assertIn('Campaign = 1 and Purchase = 1',block['quantities'][0]['question'])
        url=f"/api/workspace/runs/{r.json()['run_id']}/bundle/";exported=self.client.get(url+'?file_format=json').json()
        self.assertEqual(exported['result']['probabilities_of_causation'],block);self.assertIs(exported['p1']['specification']['monotonic_effect'],True)
        f=io.BytesIO(self.client.get(url+'?file_format=zip').content);f.name='analysis.zip'
        preview=self.client.post('/api/analysis/bundles/preview/',{'graph_id':self.graph_id,'bundle':f},format='multipart')
        self.assertEqual(preview.status_code,200,preview.content);self.assertIs(preview.json()['specification']['monotonic_effect'],True)
        self.assertEqual(preview.json()['specification']['subgroups'],['Channel'])
        checks=self.client.post('/api/analysis/checks/',{'run_id':r.json()['run_id']},format='json');self.assertEqual(checks.status_code,200,checks.content)
        plain=self.run_comparison();self.assertFalse({'monotonic_effect','subgroups'}&set(plain.json()['specification']))
    def test_named_history_and_comparison(self):
        a=self.run_comparison();b=self.run_comparison({**self.configuration(),'name':'Campaign B','method':'linear_regression'})
        self.assertEqual(a.status_code,200,a.content);self.assertEqual(b.status_code,200,b.content)
        result=self.client.post('/api/analysis/compare/',{'run_ids':[a.json()['run_id'],b.json()['run_id']]},format='json')
        self.assertEqual(result.status_code,200,result.content);self.assertTrue(result.json()['comparable_scale_and_sample'])
        # A randomized example: logistic and linear agree, so nothing is flagged.
        self.assertLess(result.json()['relative_difference'],.15);self.assertEqual(result.json()['disagreement'],'')
        self.assertEqual(len(self.client.get('/api/analysis/history/',{'graph_id':self.graph_id}).json()['runs']),2)
    def test_comparison_flags_methods_that_disagree(self):
        # Churn, month-to-month against two-year: weak overlap, so regression and weighting land far apart.
        r=self.client.post('/api/workspace/samples/churn/load/',{},format='json');self.assertEqual(r.status_code,200,r.content);gid=r.json()['graph_id']
        s={'name':'Regression','treatment':'Contract','outcome':'Churn','control_value':'Month-to-month','treatment_value':'Two year',
           'outcome_kind':'binary','event_value':'Yes','method':'linear_regression','covariates':[{'name':'tenure','kind':'numeric'},{'name':'gender','kind':'nominal','reference':'Female'}],
           'reviewed':True,'independent_units':True,'seed':42,'uncertainty':'none'}
        a=self.run_comparison(s,gid);b=self.run_comparison({**s,'name':'Weighting','method':'propensity_score_weighting'},gid)
        self.assertEqual(a.status_code,200,a.content);self.assertEqual(b.status_code,200,b.content)
        result=self.client.post('/api/analysis/compare/',{'run_ids':[a.json()['run_id'],b.json()['run_id']]},format='json').json()
        self.assertTrue(result['comparable_scale_and_sample']);self.assertGreater(result['relative_difference'],.25)
        self.assertIn('differ by',result['disagreement']);self.assertIn('overlap',result['disagreement'])
    def test_comparison_near_zero_needs_more_than_a_share_to_disagree(self):
        a=self.run_comparison();b=self.run_comparison({**self.configuration(),'name':'Campaign B','method':'linear_regression'})
        self.assertEqual(a.status_code,200,a.content);self.assertEqual(b.status_code,200,b.content);ids=[a.json()['run_id'],b.json()['run_id']]
        def compared(effects,error):
            # Rewrite the two recorded results: the rule is under test here, not the estimators.
            for run_id,effect in zip(ids,effects):
                record=RunRecord.objects.get(pk=run_id);record.payload['result']['estimated_effect']=effect
                record.payload['result']['confidence_interval']={'status':'available','standard_error':error} if error else {'status':'unavailable'}
                record.save()
            r=self.client.post('/api/analysis/compare/',{'run_ids':ids},format='json');self.assertEqual(r.status_code,200,r.content);return r.json()
        # 0.000001 against 0.000002 is 50% apart, and nothing at all against a standard error of 0.01.
        result=compared([.000001,.000002],.01);self.assertAlmostEqual(result['relative_difference'],.5)
        self.assertEqual(result['disagreement'],'');self.assertIn('smaller than one standard error',result['within_uncertainty']);self.assertEqual(result['standard_error'],.01)
        # The same share with a difference of ten standard errors is a disagreement.
        result=compared([.1,.2],.01);self.assertIn('differ by',result['disagreement']);self.assertEqual(result['within_uncertainty'],'')
        # No recorded standard error (matching, or the interval switched off): the share alone decides, as before.
        result=compared([.000001,.000002],None);self.assertIn('differ by',result['disagreement']);self.assertIsNone(result['standard_error'])
    def checks_for(self,run_id,client=None):
        return (client or self.client).post('/api/analysis/checks/',{'run_id':run_id},format='json')
    def test_checks_refer_to_the_recorded_comparison(self):
        run=self.run_comparison();self.assertEqual(run.status_code,200,run.content);run=run.json()
        r=self.checks_for(run['run_id']);self.assertEqual(r.status_code,200,r.content);checks=r.json()
        # The request names the run and nothing else: definition, rows and estimate come from the record.
        self.assertEqual(checks['comparison']['run_id'],run['run_id']);self.assertEqual(checks['comparison']['name'],'Campaign A')
        self.assertEqual(checks['specification'],run['specification']);self.assertEqual(checks['estimated_effect'],run['estimated_effect'])
        self.assertEqual(checks['analysis_rows_sha256'],run['analysis_rows_sha256']);self.assertEqual(checks['analysis_key'],run['analysis_key'])
        self.assertEqual([c['id'] for c in checks['checks']],['estimator_agreement','placebo_treatment','random_covariate','data_subsample','unobserved_confounding'])
        # A randomized campaign with a clear effect: nothing is flagged.
        self.assertEqual(checks['flagged'],[]);self.assertEqual(checks['summary'],'None of the 4 assessed checks flagged a problem.')
        stage=RunRecord.objects.get(pk=checks['run_id']);self.assertEqual(stage.operation,'p1_checks')
        self.assertEqual(stage.analysis_key,run['analysis_key']);self.assertEqual(stage.payload['comparison_run_id'],run['run_id'])
        # Named runs stay a list of comparisons.
        self.assertEqual([x['id'] for x in self.client.get('/api/analysis/history/',{'graph_id':self.graph_id}).json()['runs']],[run['run_id']])
    def test_checks_and_comparison_share_one_export(self):
        run=self.run_comparison().json();checks=self.checks_for(run['run_id']).json()
        b=self.client.get(f"/api/workspace/runs/{checks['run_id']}/bundle/?file_format=json");self.assertEqual(b.status_code,200,b.content);doc=b.json()
        self.assertEqual([(s['operation'],s['id']) for s in doc['stages']],[('p1_estimate',run['run_id']),('p1_checks',checks['run_id'])])
        self.assertEqual(doc['stages'][1]['result']['comparison']['run_id'],run['run_id']);self.assertEqual(doc['p1']['specification'],run['specification'])
        self.assertEqual(doc['stages'][0]['result']['estimated_effect'],doc['stages'][1]['result']['estimated_effect'])
        # The bundle of the checks still restores the comparison they belong to.
        f=io.BytesIO(self.client.get(f"/api/workspace/runs/{checks['run_id']}/bundle/?file_format=zip").content);f.name='checks.zip'
        preview=self.client.post('/api/analysis/bundles/preview/',{'graph_id':self.graph_id,'bundle':f},format='multipart')
        self.assertEqual(preview.status_code,200,preview.content);self.assertEqual(preview.json()['specification'],run['specification'])
    def test_checks_flag_the_churn_estimators_that_disagree(self):
        r=self.client.post('/api/workspace/samples/churn/load/',{},format='json');self.assertEqual(r.status_code,200,r.content);gid=r.json()['graph_id']
        s={'name':'Two-year contract','treatment':'Contract','outcome':'Churn','control_value':'Month-to-month','treatment_value':'Two year',
           'outcome_kind':'binary','event_value':'Yes','method':'linear_regression','covariates':[{'name':'tenure','kind':'numeric'},{'name':'gender','kind':'nominal','reference':'Female'}],
           'reviewed':True,'independent_units':True,'seed':42,'uncertainty':'none'}
        run=self.run_comparison(s,gid);self.assertEqual(run.status_code,200,run.content)
        r=self.checks_for(run.json()['run_id']);self.assertEqual(r.status_code,200,r.content);checks=r.json()
        self.assertEqual(checks['flagged'],['estimator_agreement']);agreement=checks['checks'][0]
        self.assertGreater(agreement['relative_spread'],.25);self.assertIn('differ by',agreement['summary'])
        self.assertEqual([(e['method'],e['role']) for e in agreement['estimates']],[('linear_regression','recorded'),('logistic_regression','alternative'),
            ('propensity_score_weighting','alternative'),('propensity_score_matching','alternative'),('unadjusted','reference')])
        # Every estimator ran on the rows of the recorded comparison: the recorded one reproduces it exactly.
        self.assertEqual(agreement['estimates'][0]['estimated_effect'],run.json()['estimated_effect'])
    def test_checks_are_refused_once_the_saved_graph_differs(self):
        run=self.run_comparison().json()
        edges=[{'source':a,'target':b,'directed':True} for a,b in [('Campaign','Purchase'),('PriorActivity','Purchase'),('Channel','Purchase'),('Channel','Campaign')]]
        saved=self.client.post('/api/save_graph/',{'graph_id':self.graph_id,'name':'Changed graph','nodes':[],'edges':edges},format='json')
        self.assertEqual(saved.status_code,200,saved.content)
        r=self.checks_for(run['run_id']);self.assertEqual(r.status_code,409,r.content);self.assertEqual(r.json()['code'],'stale_state')
        self.assertFalse(RunRecord.objects.filter(operation='p1_checks').exists())
    def test_checks_are_refused_when_the_recorded_estimate_does_not_come_out_again(self):
        run=self.run_comparison().json();record=RunRecord.objects.get(pk=run['run_id'])
        record.payload['result']['estimated_effect']+=.01;record.save(update_fields=['payload'])
        r=self.checks_for(run['run_id']);self.assertEqual(r.status_code,400,r.content);self.assertEqual(r.json()['code'],'not_reproduced')
        self.assertFalse(RunRecord.objects.filter(operation='p1_checks').exists())
    def test_checks_need_a_comparison_of_this_session(self):
        run=self.run_comparison().json()
        other=APIClient();other.credentials(HTTP_X_AITIOLIN_SESSION='ac'*32,HTTP_X_AITIOLIN_SEED='42')
        self.assertEqual(self.checks_for(run['run_id'],other).status_code,404)
        self.assertEqual(self.checks_for('not-a-run').status_code,400);self.assertEqual(self.checks_for(str(uuid.uuid4())).status_code,404)
        # A record of checks is not itself a comparison.
        checks=self.checks_for(run['run_id']);self.assertEqual(checks.status_code,200,checks.content)
        self.assertEqual(self.checks_for(checks.json()['run_id']).status_code,404)
    def test_a_descriptive_comparison_is_not_checked(self):
        run=self.run_comparison({**self.configuration(),'method':'descriptive_difference','covariates':[]});self.assertEqual(run.status_code,200,run.content)
        r=self.checks_for(run.json()['run_id']);self.assertEqual(r.status_code,400,r.content);self.assertEqual(r.json()['code'],'unsupported_configuration')
    def test_deletion_removes_checks_too(self):
        run=self.run_comparison().json();self.assertEqual(self.checks_for(run['run_id']).status_code,200)
        self.assertEqual(RunRecord.objects.count(),2);self.assertEqual(self.client.delete('/api/workspace/session/data/').status_code,200)
        self.assertEqual(RunRecord.objects.count(),0)
    def test_deletion_removes_analysis_records(self):
        self.assertEqual(self.run_comparison().status_code,200)
        r=self.client.delete('/api/workspace/session/data/');self.assertEqual(r.status_code,200,r.content)
        self.assertFalse(CausalGraph.objects.filter(pk=self.graph_id).exists());self.assertEqual(RunRecord.objects.count(),0)
        self.assertFalse(any(p.is_file() for p in Path(self.media).rglob('*')))
    def test_churn_real_estimator(self):
        r=self.client.post('/api/workspace/samples/churn/load/',{},format='json');self.assertEqual(r.status_code,200,r.content);gid=r.json()['graph_id']
        s={'name':'Churn one-year vs month-to-month','treatment':'Contract','outcome':'Churn','control_value':'Month-to-month','treatment_value':'One year',
           'outcome_kind':'binary','event_value':'Yes','method':'logistic_regression','covariates':[{'name':'tenure','kind':'numeric'},{'name':'gender','kind':'nominal','reference':'Female'}],
           'reviewed':True,'independent_units':True,'seed':42}
        a=self.run_comparison(s,gid);self.assertEqual(a.status_code,200,a.content);self.assertEqual(a.json()['confidence_interval']['status'],'available')
    def test_worldbank_real_estimator(self):
        import pandas as pd
        r=self.client.post('/api/workspace/samples/worldbank/load/',{},format='json');self.assertEqual(r.status_code,200,r.content);gid=r.json()['graph_id']
        g=CausalGraph.objects.get(pk=gid);f=pd.read_csv(g.data_file.path)
        cols=['health_expenditure_per_capita','child_mortality_rate','gdp_per_capita','region'];f=f[cols].dropna()
        a,b=f.health_expenditure_per_capita.quantile([.25,.75]).tolist()
        s={'name':'World Bank continuous contrast','treatment':cols[0],'outcome':cols[1],'treatment_kind':'continuous','control_value':a,'treatment_value':b,
           'method':'linear_regression','covariates':[{'name':'gdp_per_capita','kind':'numeric'},{'name':'region','kind':'nominal','reference':str(f.region.mode()[0])}],
           'missing':'complete_case','reviewed':True,'independent_units':True,'seed':42,'units':'deaths per 100 live births'}
        a=self.run_comparison(s,gid);self.assertEqual(a.status_code,200,a.content)
