import os
import tempfile
import uuid
from pathlib import Path

# Provide isolated test defaults BEFORE app imports
os.environ.setdefault("SECRET_KEY", "pytest-ephemeral-secret-key-at-least-32-chars")
_tmp_sys_db = Path(tempfile.gettempdir()) / f"ada_pytest_system_{os.getpid()}_{uuid.uuid4().hex[:8]}.db"
os.environ["SYSTEM_DB_URL"] = f"sqlite:///{_tmp_sys_db.as_posix()}"
