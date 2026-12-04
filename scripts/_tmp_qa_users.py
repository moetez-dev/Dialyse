"""Cree ou supprime les comptes QA temporaires du test Playwright."""
import json
import os
import secrets
import sys
import uuid

DJANGO_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "app",
    "api",
    "django",
)
sys.path.insert(0, DJANGO_ROOT)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "PFA.settings")

import django

django.setup()

from django.contrib.auth.hashers import make_password

from accounts.models import Role, User

action = sys.argv[1] if len(sys.argv) > 1 else "create"

if action == "create":
    suffix = uuid.uuid4().hex[:10]
    password = f"QaE2E-{secrets.token_urlsafe(18)}-Aa1!"
    created = {}
    for role_name, key in (("Admin", "admin"), ("Technicien", "tech")):
        role, _ = Role.objects.get_or_create(name=role_name)
        username = f"__qa_e2e_{key}_{suffix}"
        user = User.objects.create(
            username=username,
            email=f"{username}@local.invalid",
            role=role,
        )
        user.password = make_password(password)
        user.first_login = False
        user.is_active = True
        user.save()
        created[key] = username
    created["password"] = password
    print(json.dumps(created))
elif action == "delete":
    usernames = sys.argv[2:]
    deleted, _ = User.objects.filter(username__in=usernames).delete()
    print(f"DELETED {deleted}")
else:
    raise SystemExit(f"action inconnue: {action}")
