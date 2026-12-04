"""Crée un compte local sans jamais exposer le mot de passe dans l'historique.

Le mot de passe n'est pas accepté en argument de ligne de commande (il
apparaîtrait dans l'historique du shell et dans la liste des processus). Il est
lu depuis une variable d'environnement, ou saisi deux fois via ``getpass``.

Exemples :

    python manage.py create_local_account --username demo.nurse --role Infirmier --email demo@example.invalid
    PFA_LOCAL_PASSWORD='...' python manage.py create_local_account --username demo.admin --role Admin --ready
"""

from __future__ import annotations

import getpass
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Role, User

CANONICAL_ROLES = {
    "admin": "Admin",
    "docteur": "Docteur",
    "infirmier": "Infirmier",
    "technicien": "Technicien",
}
MIN_PASSWORD_LENGTH = 12


class Command(BaseCommand):
    help = (
        "Crée un compte local avec un mot de passe saisi hors ligne. "
        "Refuse d'écraser un compte existant."
    )

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument("--role", required=True, help="Admin, Docteur, Infirmier ou Technicien")
        parser.add_argument("--email", default="")
        parser.add_argument(
            "--password-env",
            default="PFA_LOCAL_PASSWORD",
            help="Variable d'environnement contenant le mot de passe (défaut : PFA_LOCAL_PASSWORD)",
        )
        parser.add_argument(
            "--ready",
            action="store_true",
            help="Marque la première connexion comme déjà effectuée (compte de démonstration local).",
        )

    def handle(self, *args, **options):
        username = options["username"].strip()
        role_key = options["role"].strip().lower()
        email = (options["email"] or "").strip() or None
        if not username:
            raise CommandError("Le nom d'utilisateur est obligatoire.")
        if role_key not in CANONICAL_ROLES:
            raise CommandError("Rôle invalide. Utilisez Admin, Docteur, Infirmier ou Technicien.")
        canonical_role = CANONICAL_ROLES[role_key]

        password_env = options["password_env"]
        password = os.environ.get(password_env, "")
        if password:
            self.stdout.write(
                self.style.WARNING(
                    f"Mot de passe lu depuis la variable {password_env}. "
                    "Pensez à la retirer de l'environnement du shell."
                )
            )
            confirmation = password
        else:
            password = getpass.getpass("Mot de passe (non affiché) : ")
            confirmation = getpass.getpass("Confirmation : ")

        if password != confirmation:
            raise CommandError("Les deux saisies ne correspondent pas.")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise CommandError(
                f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères."
            )

        with transaction.atomic():
            if User.objects.filter(username=username).exists():
                raise CommandError(
                    "Ce nom d'utilisateur existe déjà. Aucun compte n'a été modifié."
                )
            if email and User.objects.filter(email__iexact=email).exists():
                raise CommandError("Cette adresse e-mail est déjà utilisée. Aucun compte n'a été créé.")

            role, _ = Role.objects.get_or_create(name=canonical_role)
            user = User.objects.create(
                username=username,
                password=password,
                email=email,
                role=role,
                first_login=not options["ready"],
                is_active=True,
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"Compte créé : id={user.id}, username={user.username}, "
                f"role={user.role.name}, first_login={user.first_login}."
            )
        )
        if user.first_login:
            self.stdout.write(
                "Le compte devra changer son mot de passe à la première connexion."
            )
        else:
            self.stdout.write(
                "Compte marqué prêt : la première connexion ne demandera pas de changement."
            )
        self.stdout.write("Le mot de passe n'a jamais été affiché ni transmis par argument.")
