import subprocess

containers = [
    'macros-macros-exec-1',
    'macros-dashboard-1',
    'macros-macros-learner-1',
    'macros-risk-guard-1',
    'macros-upstox-token-refresh-1',
    'macros-upstox-ip-cron-1',
    'macros-exec-watchdog-1'
]

for c in containers:
    if "dashboard" in c:
        cmd = ["docker", "exec", "-i", c, "python", "-c", "from dashboard.app import get_redis_client; print('ping OK' if get_redis_client().ping() else 'ping FAILED')"]
    else:
        cmd = ["docker", "exec", "-i", c, "python", "-c", "from login.upstox_login import get_redis_client; print('ping OK' if get_redis_client().ping() else 'ping FAILED')"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    out = res.stdout.strip()
    err = res.stderr.strip()
    print(f"{c}: {out or err}")
