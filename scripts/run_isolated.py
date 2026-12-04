"""
Execute un script d'integration du depot sur une COPIE isolee de la base.

Les scripts `test_e2e_pipeline.py` et `run_real_image_validation.py` creent
et suppriment des enregistrements : les executer tels quels toucherait la
base de developpement de l'utilisateur. Ce lanceur redirige la base vers un
fichier temporaire, execute le script, puis supprime la copie.

Usage : python scripts/run_isolated.py <script.py> [arguments...]
"""
import os
import runpy
import shutil
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DJANGO_ROOT = os.path.join(REPO_ROOT, "app", "api", "django")

sys.path.insert(0, DJANGO_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

original = settings.DATABASES["default"]["NAME"]
workdir = tempfile.mkdtemp(prefix="pfa-isolated-")
copy = os.path.join(workdir, "db.sqlite3")
shutil.copy2(original, copy)
settings.DATABASES["default"]["NAME"] = copy

from django.db import connections  # noqa: E402

connections["default"].close()

# Les services manipulent aussi MEDIA_ROOT : on l'isole pour ne rien
# ecrire dans le dossier media de l'utilisateur.
media_copy = os.path.join(workdir, "media")
os.makedirs(os.path.join(media_copy, "machine_images"), exist_ok=True)
settings.MEDIA_ROOT = media_copy

target = sys.argv[1]
sys.argv = sys.argv[1:]

try:
    runpy.run_path(target, run_name="__main__")
    code = 0
except SystemExit as exc:
    code = exc.code or 0
finally:
    try:
        connections["default"].close()
    except Exception:
        pass
    shutil.rmtree(workdir, ignore_errors=True)

sys.exit(code)
