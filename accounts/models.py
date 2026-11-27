from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower


class UsuarioManager(BaseUserManager):
    use_in_migrations = True

    def get_by_natural_key(self, username):
        return self.get(email__iexact=username)

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Informe um e-mail.")
        email = self.normalize_email(email).strip().lower()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.full_clean(exclude=["password"])
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("tipo_perfil", Usuario.Perfil.ADMINISTRADOR)
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("esta_ativo", True)
        if extra_fields["tipo_perfil"] != Usuario.Perfil.ADMINISTRADOR:
            raise ValueError("O superusuário deve ter perfil ADMINISTRADOR.")
        if not extra_fields["is_staff"] or not extra_fields["is_superuser"]:
            raise ValueError("O superusuário deve ter is_staff e is_superuser ativos.")
        if not extra_fields["esta_ativo"]:
            raise ValueError("O superusuário deve ser criado ativo.")
        return self.create_user(email, password, **extra_fields)


class Usuario(AbstractBaseUser, PermissionsMixin):
    class Perfil(models.TextChoices):
        ADMINISTRADOR = "ADMINISTRADOR", "Administrador"
        COMUM = "COMUM", "Usuário comum"

    nome = models.CharField("nome", max_length=150)
    email = models.EmailField("e-mail", max_length=150, unique=True)
    tipo_perfil = models.CharField(
        "perfil", max_length=20, choices=Perfil.choices, default=Perfil.COMUM
    )
    esta_ativo = models.BooleanField("conta ativa", default=True)
    is_staff = models.BooleanField("acesso ao Django Admin", default=False)

    objects = UsuarioManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["nome"]

    class Meta:
        verbose_name = "usuário"
        verbose_name_plural = "usuários"
        ordering = ["nome", "pk"]
        constraints = [
            models.UniqueConstraint(Lower("email"), name="usuario_email_sem_distincao_caixa"),
            models.CheckConstraint(
                condition=models.Q(tipo_perfil__in=["ADMINISTRADOR", "COMUM"]),
                name="usuario_perfil_valido",
            ),
        ]

    @property
    def is_active(self):
        # O ModelBackend também verifica este atributo ao restaurar a sessão.
        return self.esta_ativo

    @property
    def is_administrador(self):
        return self.esta_ativo and self.tipo_perfil == self.Perfil.ADMINISTRADOR

    def clean(self):
        super().clean()
        self.email = self.__class__.objects.normalize_email(self.email).strip().lower()
        if self.is_superuser and self.tipo_perfil != self.Perfil.ADMINISTRADOR:
            raise ValidationError({"tipo_perfil": "Superusuários devem manter o perfil Administrador."})

    def save(self, *args, **kwargs):
        self.email = self.__class__.objects.normalize_email(self.email).strip().lower()
        self.is_staff = self.tipo_perfil == self.Perfil.ADMINISTRADOR
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"is_staff"}
        return super().save(*args, **kwargs)

    def get_full_name(self):
        return self.nome

    def get_short_name(self):
        return self.nome.split()[0] if self.nome else self.email

    def __str__(self):
        return f"{self.nome} ({self.email})"
