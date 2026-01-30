# LLM_on_RuleBase_PSI_V0R0M0
This RuleBase PSI is NOT applied LLM, but can cooperate with LLM through "REPO\runs\one_node\_latest\meta\operator_spec.json", that is RuleBase operator. 

Starter command and Execution sample is this.
(base) C:\Users\ohsug\LLM_on_RuleBase_PSI_V0R0M1>python -m tools.run_one_node4plugin   --data_dir data/rice_v0_on_CAP   --runs_dir runs/one_node   --run_meta configs/rice_demand_adjust_demo.json
[run_one_node4plugin] run_meta source=--run_meta path=configs\rice_demand_adjust_demo.json keys=['scenario', 'demand_adjust', 'config']
[run_one_node4plugin] run_meta_path= configs\rice_demand_adjust_demo.json
[run_one_node4plugin] loaded meta keys= ['scenario', 'demand_adjust', 'config']
[hooks] loaded plugin: pysi.plugins.one_node.after_run.decide_operator_spec
[hooks] loaded plugin: pysi.plugins.one_node.after_run.diagnose_one_node
[hooks] loaded plugin: pysi.plugins.one_node.after_run.export_bundle
[hooks] loaded plugin: pysi.plugins.one_node.before_load.apply_operator_spec
[hooks] loaded plugin: pysi.plugins.one_node.before_load.demand_adjust_csv
[hooks] loaded plugin: pysi.plugins.one_node.before_load.production_adjust_cap_csv
[hooks] loaded plugin: pysi.plugins.one_node.before_load.production_adjust_timeseries_csv
[STEP:APPLY] purpose=expand operator_spec into run_meta for before_load
[STEP:APPLY] meta_dir=runs\one_node\20260130_102124\meta run_dir=runs\one_node\20260130_102124
[before_load.apply_operator_spec] meta_path= runs\one_node\20260130_102124\meta\run_meta.json
[before_load.apply_operator_spec] meta_dir exists= True
[STEP:APPLY] source current=None prev=runs\one_node\_latest\meta\operator_spec.json
[STEP:APPLY] result applied=1 skipped=0 errors=0 meta_updated=run_meta.json
[STEP:PROD_ADJ_TS] cfg source keys: ['diagnose', 'decide', 'domain', 'production_adjust_timeseries']
[STEP:PROD_ADJ_TS] cfg raw: {'months': ['2026-09', '2026-10'], 'rate': 0.0, 'delta': 116.0, 'enabled': True}
[STEP:PROD_ADJ_TS] rate=0.0 (1+rate=1.0) delta=116.0 cfg={'months': ['2026-09', '2026-10'], 'rate': 0.0, 'delta': 116.0, 'enabled': True}
[STEP:PROD_ADJ_TS] purpose=adjust virtual_node_timeseries.csv production rows by months/delta(+116.0)
[STEP:PROD_ADJ_TS] file=runs\one_node\20260130_102124\input\virtual_node_timeseries.csv
[STEP:PROD_ADJ_TS] months_iso=['2026-09', '2026-10'] matched_rows=2
[before_load] no demand_adjust config (months empty or rate=0), skip
[STEP:PROD_ADJ_CAP] purpose=adjust capacity_P.csv by months/rate from run_meta.production_adjust
[STEP:PROD_ADJ_CAP] production_adjust cfg={}
[before_load.production_adjust_cap_csv] no production_adjust config; skip
[STEP:PROD_ADJ_CAP] no production_adjust config; skip
months: ['2026-01', '2026-02', '2026-03'] . ['2028-10', '2028-11', '2028-12']
total demand: 3492.0
total production: 3492.0
ending inventory: 600.0
total backlog(end): 0.0
total waste: 0.0
total over_i (soft cap overage): 0.0
[one_node.export_bundle] copied meta json -> output/: 2 file(s)
[one_node.export_bundle] wrote: runs\one_node\20260130_102124\output\psi_overview__20260130_102124.png
[one_node.diagnose] thresholds source = scenario_config:configs\rice_demand_adjust_demo.json
[one_node.diagnose] thresholds applied: lookback_months=12, inv_months=2.0, reco_rate=1.5, backlog_thr=0.0
[STEP:DIAGNOSE] purpose=make issues from PSI result
[STEP:DIAGNOSE] thresholds seasonal_prebuild_lookback_months=12 inv_months=2.0 backlog_th=0.0 reco_rate=1.5
[STEP:DIAGNOSE] issues=['SHORTAGE']
[one_node.diagnose] wrote: runs\one_node\20260130_102124\output\diagnosis.json
[one_node.diagnose] wrote: runs\one_node\20260130_102124\meta\diagnosis_report.json
[STEP:DECIDE] override rate by config.diagnose.seasonal_prebuild_reco_rate=1.5
[one_node.decide_spec] wrote: runs\one_node\20260130_102124\meta\operator_spec.json
