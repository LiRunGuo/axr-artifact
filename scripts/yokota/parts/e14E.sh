#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14E
#SBATCH --time=16:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14E_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14E_%j.err
# PLAN_E14.md: ybatch does not pass arguments, so every part has its own wrapper around run_E14_job.sh
exec bash $HOME/workspace/sigmod/scripts/yokota/run_E14_job.sh E14E N4,DS4b C0,C6,C6@b1024,C6@b4096,C6@b8192
