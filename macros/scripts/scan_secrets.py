import os
import re
import hashlib

# Pattern for potential credentials/tokens
patterns = [
    re.compile(r'(?i)(upstox_api_key|upstox_secret|upstox_pin|upstox_totp_secret|postgres_password|redis_password|risk_signing_key|discord_webhook_url)\s*[:=]\s*["\']?([^"\'\s]{6,})["\']?'),
    re.compile(r'https://discord(?:app)?\.com/api/webhooks/[0-9]+/[a-zA-Z0-9_\-]+'),
    re.compile(r'(?i)bearer\s+ey[a-zA-Z0-9_\-\.]{20,}'),
]

findings = []
safe_tokens = {'unknown', 'dummy', 'localhost', 'postgres', 'test', 'fake', 'none', 'git-sha', 'true', 'false', 'sha256'}

reports_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'reports')

for root, _, files in os.walk(reports_dir):
    for f in sorted(files):
        if not f.endswith('.md'):
            continue
        p = os.path.join(root, f)
        with open(p, 'r', encoding='utf-8', errors='ignore') as fp:
            for idx, line in enumerate(fp, 1):
                for pat in patterns:
                    for m in pat.finditer(line):
                        val = m.group(0)
                        # Check if matches safe keywords
                        if any(s in val.lower() for s in safe_tokens):
                            continue
                        h = hashlib.sha256(val.encode('utf-8')).hexdigest()[:12]
                        findings.append((f, idx, h, val[:25] + '...'))

print(f"Total files scanned: {len([f for f in os.listdir(reports_dir) if f.endswith('.md')])}")
print(f"Total potential secret findings: {len(findings)}")
for f, idx, h, snip in findings:
    print(f"  [{f}:{idx}] Hash:{h} -> {snip}")
