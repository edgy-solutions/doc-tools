"""Clone a repository with a token that is read at clone time.

A token must never be a ``Config`` default: a default is part of the job's
config schema, so a token read from the environment at import is published
with it. The token is named by its environment variable and read here, handed
to git through git's environment config (a command line is readable by any
process on the host), and redacted, with its header form, from the logged
error.
"""
import base64
import os
import subprocess


def clone_with_env_token(repo_url: str, branch: str, dest: str, *, token_env: str,
                         username: str, ssl_verify: bool, logger) -> None:
    """``git clone -b branch --single-branch repo_url dest``.

    Raises ``RuntimeError("git clone failed (see logs)")`` from outside the
    handler, with neither a cause nor a context, so neither the token nor git's own text rides on the exception.
    """
    git_cmd = ["git"]
    env = dict(os.environ)
    token = os.environ.get(token_env, "")
    secrets = []
    if token:
        auth = base64.b64encode(f"{username}:{token}".encode()).decode()
        secrets = [auth, token]
        env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader",
                    "GIT_CONFIG_VALUE_0": f"Authorization: Basic {auth}"})
    if not ssl_verify:
        git_cmd.extend(["-c", "http.sslVerify=false"])
    git_cmd.extend(["clone", "-b", branch, "--single-branch", repo_url, dest])
    failed = False
    try:
        subprocess.run(git_cmd, check=True, capture_output=True, text=True, env=env)
    except subprocess.CalledProcessError as e:
        stderr = str(e.stderr or "")
        for secret in secrets:
            stderr = stderr.replace(secret, "<redacted>")
        logger.error(f"git clone failed: {stderr}")
        failed = True
    # Raised OUTSIDE the except block: `from None` only hides the context from
    # the traceback, and `__context__` would still hold the CalledProcessError
    # with git's unredacted stderr.
    if failed:
        raise RuntimeError("git clone failed (see logs)")
