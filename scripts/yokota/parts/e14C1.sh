#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14C1
#SBATCH --time=7-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14C1_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14C1_%j.err
# PLAN_E14.md: ybatch does not pass arguments, so every part has its own wrapper around run_E14_job.sh
exec bash $HOME/workspace/sigmod/scripts/yokota/run_E14_job.sh E14C N16 C0@k1,C1i@k1,C6@k1,C0@k2,C1i@k2,C6@k2,C0@k4,C1i@k4,C6@k4,C0@k8,C1i@k8,C6@k8,C0@k16,C1i@k16,C6@k16
