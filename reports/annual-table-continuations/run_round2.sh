#!/bin/bash
# Second-round evaluation, run from the repository root. Han bigram scoring is switched on for all three evaluators.
set -eu
R=reports/annual-table-continuations
export PYTHONPATH=$PWD/src PYTHONUNBUFFERED=1 FORGEFLOW_HYBRID_HAN_BIGRAMS=1
.venv/bin/python $R/run_cpu_embeddings.py preparation/s2/evaluation/hybrid/run_modes.py --modes hybrid
.venv/bin/python $R/run_cpu_embeddings.py preparation/s4/real-reports/run_qa.py --reports ../finreports --out $R/round2
.venv/bin/python $R/run_cpu_embeddings.py preparation/s6/multi-agent/run_arms.py --sets heldout confirm --reports ../finreports --out $R/round2
