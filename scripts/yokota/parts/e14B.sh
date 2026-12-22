#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14B
#SBATCH --time=7-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14B_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14B_%j.err
# PLAN_E14.md: ybatch does not pass arguments, so every part has its own wrapper around run_E14_job.sh
exec bash $HOME/workspace/sigmod/scripts/yokota/run_E14_job.sh E14B N4,N16,H4o,DS4b,DS4c C0@k1,C1i@k1,C6@k1
