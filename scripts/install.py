#!/usr/bin/env python3
"""Install without downloading build dependencies."""
import sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from agent_wiki.cli import main
raise SystemExit(main(['install-bin', *sys.argv[1:]]))
