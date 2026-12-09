"""Bundled Skillq CLI, installers, and read-only discovery engine.

The legacy scripts remain runnable as standalone files so their existing
installer, watcher, and rollback contracts do not change.
"""
import os
from pathlib import Path
import sys


def _exec(script):
    path = Path(__file__).resolve().with_name(script)
    os.execv(sys.executable, [sys.executable, str(path), *sys.argv[1:]])


def main():
    _exec('skillq.py')


def setup():
    _exec('install.py')
