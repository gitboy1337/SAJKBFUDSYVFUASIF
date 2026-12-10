"""Consistent SQLite backup for the constructor registry and all mirror databases."""
import os, sqlite3
from pathlib import Path

root=Path(os.getenv('DATA_DIR','/app/data'))
out=Path(os.getenv('BACKUP_DIR',str(root/'backups'))); out.mkdir(parents=True,exist_ok=True)
for src in root.rglob('*.sqlite3'):
    if 'backups' in src.parts: continue
    dest=out/(str(src.relative_to(root)).replace('/','__')+'.bak.sqlite3')
    with sqlite3.connect(src) as source, sqlite3.connect(dest) as target:
        source.backup(target)
    print(f'Backed up {src.relative_to(root)} -> {dest}')
