#!/usr/bin/env python3
"""Legacy text entry; upsert writes only unless --commit is supplied."""
import sys
from pathlib import Path
sys.dont_write_bytecode = True
source = Path(__file__).resolve().parents[1] / 'src'
if source.is_dir():
    sys.path.insert(0, str(source))
from agent_wiki.engine import SECRET_PATTERNS
from agent_wiki.cli import main
if __name__ == '__main__':
    raise SystemExit(main(legacy=True))
