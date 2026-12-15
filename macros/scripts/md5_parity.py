import subprocess, hashlib, os

result = subprocess.run(['git','diff','--name-only','c56bea3','HEAD'], capture_output=True, text=True, cwd='macros')
changed = [f for f in result.stdout.strip().splitlines() 
           if 'test' not in f.lower() and not f.endswith('.md')]

# repo root is d:\project\Marcos, files are relative to that
repo_root = os.getcwd()
print(f'Non-test changed files since c56bea3: {len(changed)}')
print()
mismatches = []
for filepath in sorted(changed):
    r = subprocess.run(['git','show',f'HEAD:{filepath}'], capture_output=True, cwd='macros')
    if r.returncode != 0:
        print(f'  DELETED  {filepath}')
        continue
    git_hash = hashlib.md5(r.stdout).hexdigest()
    # filepath is relative to macros/ subdir (e.g. macros/core/engine.py -> core/engine.py)
    # strip leading 'macros/' prefix
    rel = filepath[len('macros/'):] if filepath.startswith('macros/') else filepath
    full_path = os.path.join(repo_root, 'macros', rel)
    if os.path.exists(full_path):
        with open(full_path,'rb') as fh:
            wt_hash = hashlib.md5(fh.read()).hexdigest()
        match = 'MATCH   ' if git_hash == wt_hash else 'MISMATCH'
        if git_hash != wt_hash:
            mismatches.append(filepath)
    else:
        full_path2 = os.path.join(repo_root, filepath)
        if os.path.exists(full_path2):
            with open(full_path2,'rb') as fh:
                wt_hash = hashlib.md5(fh.read()).hexdigest()
            match = 'MATCH_ROOT' if git_hash == wt_hash else 'MISMATCH_ROOT'
            if git_hash != wt_hash:
                mismatches.append(filepath)
        else:
            wt_hash = '--------'
            match = 'MISSING '
    name = filepath[-52:] if len(filepath)>52 else filepath
    print(f'  {match}  ...{name}  git={git_hash[:8]}  wt={wt_hash[:8]}')
print()
print(f'Total MATCH: {len(changed)-len(mismatches)} / {len(changed)}')
print(f'Mismatches: {len(mismatches)}')
for m in mismatches: print(f'  {m}')
