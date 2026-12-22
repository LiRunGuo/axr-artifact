#!/bin/bash
#YBATCH -r threadripper-3960x_8
#SBATCH -N 1
#SBATCH -J sigmod-e14D
#SBATCH --time=7-00:00:00
#SBATCH --output=<home>/workspace/logs/sigmod/e14D_%j.out
#SBATCH --error=<home>/workspace/logs/sigmod/e14D_%j.err
# PLAN_E14.md: ybatch does not pass arguments, so every part has its own wrapper around run_E14_job.sh
exec bash $HOME/workspace/sigmod/scripts/yokota/run_E14_job.sh E14D N4,DS4b C0@cl1,C1i@cl1,C6@cl1,C0@cl2,C1i@cl2,C6@cl2,C0@cl4,C1i@cl4,C6@cl4,C0@cl8,C1i@cl8,C6@cl8
