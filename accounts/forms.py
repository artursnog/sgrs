from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from bookings.forms import ConfirmaEncerramentoMixin
from core.forms import BootstrapFormMixin

from .models import Usuario


class LoginForm(BootstrapFormMixin, AuthenticationForm):
    username = forms.EmailField(
        label="E-mail", max_length=150,
        widget=forms.EmailInput(attrs={"autocomplete": "username", "autofocus": True}),
    )
    password = forms.CharField(
        label="Senha", strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )
    error_messages = {
        "invalid_login": "E-mail ou senha inválidos. Verifique também se sua conta está ativa.",
        "inactive": "Esta conta está inativa. Procure a administração.",
    }


class UsuarioFormBase(BootstrapFormMixin, forms.ModelForm):
    password1 = forms.CharField(
        label="Senha", strip=False, required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="Use pelo menos 8 caracteres; evite senhas comuns ou somente numéricas.",
    )
    password2 = forms.CharField(
        label="Confirme a senha", strip=False, required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = Usuario
        fields = ["nome", "email", "tipo_perfil", "esta_ativo", "password1", "password2"]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        users = Usuario.objects.filter(email__iexact=email)
        if self.instance.pk:
            users = users.exclude(pk=self.instance.pk)
        if users.exists():
            raise ValidationError("Já existe um usuário com este e-mail.")
        return email

    def clean(self):
        cleaned = super().clean()
        password1, password2 = cleaned.get("password1"), cleaned.get("password2")
        if password1 != password2:
            self.add_error("password2", "As senhas não coincidem.")
        if password1:
            # Validação usa os novos dados pessoais, inclusive durante edição.
            self.instance.nome = cleaned.get("nome", self.instance.nome)
            self.instance.email = cleaned.get("email", self.instance.email)
            try:
                validate_password(password1, self.instance)
            except ValidationError as error:
                self.add_error("password1", error)
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get("password1"):
            user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
            self.save_m2m()
        return user


class UsuarioCreateForm(UsuarioFormBase):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password1"].required = True
        self.fields["password2"].required = True


class UsuarioUpdateForm(ConfirmaEncerramentoMixin, UsuarioFormBase):
    pede_motivo = False  # motivo fixo: conta desativada

    def reservas_afetadas(self, cleaned):
        # Só quando a conta estava ativa (no banco) e passa a inativa.
        if cleaned.get("esta_ativo") or not Usuario.objects.filter(pk=self.instance.pk, esta_ativo=True).exists():
            return None
        from bookings.services import reservas_futuras

        return reservas_futuras(usuario=self.instance)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password1"].help_text = "Deixe os dois campos vazios para manter a senha atual."


    def _deixaria_sem_administrador(self, cleaned):
        """True se salvar estes dados deixaria o sistema sem nenhum administrador ativo.

        `self.instance.pk` identifica a conta em edição. `cleaned` traz os novos
        valores de "tipo_perfil" e "esta_ativo" (use .get(): um campo inválido
        não aparece no dicionário). O estado atual das contas está no banco.
        """
        continua_administrador = (
            cleaned.get("tipo_perfil") == Usuario.Perfil.ADMINISTRADOR and cleaned.get("esta_ativo")
        )
        if continua_administrador:
            return False
        ativos = Usuario.objects.filter(tipo_perfil=Usuario.Perfil.ADMINISTRADOR, esta_ativo=True)
        # Só há risco se a conta em edição é hoje um administrador ativo (lido do
        # banco, pois a instância já recebeu os valores novos do formulário).
        if not ativos.filter(pk=self.instance.pk).exists():
            return False
        # Vale para qualquer edição, não só a da própria conta: precisa sobrar
        # ao menos um administrador ativo além da conta em edição.
        return not ativos.exclude(pk=self.instance.pk).exists()

    def clean(self):
        cleaned = super().clean()
        if self._deixaria_sem_administrador(cleaned):
            raise ValidationError(
                "Esta é a única conta de administrador ativa. Promova ou reative outro "
                "administrador antes de rebaixar ou desativar esta conta."
            )
        return cleaned
