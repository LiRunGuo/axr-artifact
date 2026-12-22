#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14A
#SBATCH --time=7-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14A_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14A_%j.err
# PLAN_E14.md: ybatch does not pass arguments, so every part has its own wrapper around run_E14_job.sh
exec bash $HOME/workspace/sigmod/scripts/yokota/run_E14_job.sh E14A N4,N16,H4o,DS4b,DS4c C0,C1i,C6
