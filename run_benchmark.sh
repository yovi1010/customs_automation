#!/bin/bash
export PYTHONPATH=/rom/overlay/root/app/.venv/lib/python3.11/site-packages:$PYTHONPATH
export PYTHONPATH=src:$PYTHONPATH
python benchmark_processor.py
