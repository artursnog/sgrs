from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from .forms import UsuarioCreateForm, UsuarioUpdateForm

Usuario = get_user_model()


class AutenticacaoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_user(
            email="admin@ufersa.edu.br", nome="Administração", password="UmaSenhaForte!928",
            tipo_perfil=Usuario.Perfil.ADMINISTRADOR,
        )
        cls.comum = Usuario.objects.create_user(
            email="aluno@ufersa.edu.br", nome="Pessoa Comum", password="UmaSenhaForte!928",
        )
        cls.inativo = Usuario.objects.create_user(
            email="inativo@ufersa.edu.br", nome="Conta Inativa", password="UmaSenhaForte!928",
            esta_ativo=False,
        )

    def test_ca01_inativo_nao_autentica_com_senha_correta(self):
        self.assertIsNone(authenticate(email=self.inativo.email, password="UmaSenhaForte!928"))
        response = self.client.post(reverse("login"), {
            "username": self.inativo.email, "password": "UmaSenhaForte!928",
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(response, "E-mail ou senha inválidos")

    def test_login_email_sem_distincao_de_caixa(self):
        response = self.client.post(reverse("login"), {
            "username": "ALUNO@UFERSA.EDU.BR", "password": "UmaSenhaForte!928",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.comum.pk)

    def test_sessao_existente_bloqueada_apos_desativacao(self):
        self.client.force_login(self.admin)
        Usuario.objects.filter(pk=self.admin.pk).update(esta_ativo=False)
        response = self.client.get(reverse("accounts:user_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_ca08_comum_nao_consulta_nem_altera_contas(self):
        self.client.force_login(self.comum)
        endpoints = [
            reverse("accounts:user_list"), reverse("accounts:user_create"),
            reverse("accounts:user_update", args=[self.admin.pk]),
        ]
        for endpoint in endpoints:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.get(endpoint).status_code, 403)
                self.assertEqual(self.client.post(endpoint, {"esta_ativo": False}).status_code, 403)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.esta_ativo)

    def test_contas_nao_aparecem_para_anonimo(self):
        response = self.client.get(reverse("accounts:user_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_admin_cadastra_conta_com_senha_hash(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("accounts:user_create"), {
            "nome": "Pessoa Nova", "email": "nova@ufersa.edu.br", "tipo_perfil": "COMUM",
            "esta_ativo": "on", "password1": "OutraSenhaForte!498", "password2": "OutraSenhaForte!498",
        })
        self.assertRedirects(response, reverse("accounts:user_list"))
        user = Usuario.objects.get(email="nova@ufersa.edu.br")
        self.assertTrue(user.check_password("OutraSenhaForte!498"))
        self.assertNotEqual(user.password, "OutraSenhaForte!498")

    def test_admin_desativa_conta_sem_apagar_historico(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("accounts:user_update", args=[self.comum.pk]), {
            "nome": self.comum.nome, "email": self.comum.email, "tipo_perfil": "COMUM",
            "password1": "", "password2": "",
        })
        self.assertRedirects(response, reverse("accounts:user_list"))
        self.comum.refresh_from_db()
        self.assertFalse(self.comum.esta_ativo)
        self.assertFalse(self.comum.is_active)
        self.assertTrue(self.comum.check_password("UmaSenhaForte!928"))

    def test_alteracao_da_propria_senha_preserva_sessao(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("accounts:user_update", args=[self.admin.pk]), {
            "nome": self.admin.nome, "email": self.admin.email, "tipo_perfil": "ADMINISTRADOR",
            "esta_ativo": "on", "password1": "NovaSenhaSegura!687", "password2": "NovaSenhaSegura!687",
        })
        self.assertRedirects(response, reverse("accounts:user_list"))
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("NovaSenhaSegura!687"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.admin.pk)

    def test_django_admin_tambem_exige_perfil_administrador(self):
        # Flags legadas de staff/superuser não podem contornar o perfil do SGRS.
        # Login atualiza last_login via save(), que sincroniza is_staff com o
        # perfil. Simule flags legadas somente depois de estabelecer a sessão.
        self.client.force_login(self.comum)
        Usuario.objects.filter(pk=self.comum.pk).update(is_staff=True, is_superuser=True)
        self.comum.refresh_from_db()
        response = self.client.get(reverse("admin:accounts_usuario_changelist"))
        self.assertEqual(response.status_code, 403)


class UsuarioFormsTests(TestCase):
    def test_criacao_exige_senha_forte(self):
        form = UsuarioCreateForm(data={
            "nome": "Pessoa", "email": "pessoa@ufersa.edu.br", "tipo_perfil": "COMUM",
            "esta_ativo": "on", "password1": "123", "password2": "123",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("password1", form.errors)

    def test_email_unico_independente_de_caixa(self):
        Usuario.objects.create_user(nome="Primeira", email="pessoa@ufersa.edu.br", password="UmaSenhaForte!928")
        form = UsuarioCreateForm(data={
            "nome": "Segunda", "email": "PESSOA@UFERSA.EDU.BR", "tipo_perfil": "COMUM",
            "esta_ativo": "on", "password1": "OutraSenhaForte!498", "password2": "OutraSenhaForte!498",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

    def test_edicao_sem_senha_preserva_hash(self):
        user = Usuario.objects.create_user(nome="Pessoa", email="pessoa@ufersa.edu.br", password="UmaSenhaForte!928")
        original_hash = user.password
        form = UsuarioUpdateForm(instance=user, data={
            "nome": "Nome Atualizado", "email": user.email, "tipo_perfil": "COMUM", "esta_ativo": "on",
            "password1": "", "password2": "",
        })
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        user.refresh_from_db()
        self.assertEqual(user.password, original_hash)

    def test_superusuario_obrigatoriamente_administrador(self):
        user = Usuario.objects.create_superuser(
            nome="Super", email="super@ufersa.edu.br", password="UmaSenhaForte!928",
        )
        self.assertTrue(user.is_administrador)
        self.assertTrue(user.is_staff)
        user.tipo_perfil = Usuario.Perfil.COMUM
        with self.assertRaises(ValidationError):
            user.full_clean()


class UltimoAdministradorTests(TestCase):
    """O sistema nunca pode ficar sem administrador ativo (ON-04, DN-01)."""

    def setUp(self):
        self.admin = Usuario.objects.create_user(
            email="unico@ufersa.edu.br", nome="Única Administradora", password="UmaSenhaForte!928",
            tipo_perfil=Usuario.Perfil.ADMINISTRADOR,
        )
        self.comum = Usuario.objects.create_user(
            email="comum@ufersa.edu.br", nome="Pessoa Comum", password="UmaSenhaForte!928",
        )
        self.client.force_login(self.admin)

    def editar(self, user, **overrides):
        data = {"nome": user.nome, "email": user.email, "tipo_perfil": user.tipo_perfil,
                "esta_ativo": "on" if user.esta_ativo else "", "password1": "", "password2": ""}
        data.update(overrides)
        return self.client.post(reverse("accounts:user_update", args=[user.pk]), data)

    def administradores_ativos(self):
        return Usuario.objects.filter(tipo_perfil=Usuario.Perfil.ADMINISTRADOR, esta_ativo=True).count()

    def test_unico_administrador_nao_pode_se_rebaixar(self):
        response = self.editar(self.admin, tipo_perfil=Usuario.Perfil.COMUM)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "única conta de administrador ativa")
        self.assertEqual(self.administradores_ativos(), 1)

    def test_unico_administrador_nao_pode_se_desativar(self):
        response = self.editar(self.admin, esta_ativo="")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.administradores_ativos(), 1)

    def test_unico_administrador_ainda_edita_os_proprios_dados(self):
        response = self.editar(self.admin, nome="Nome Novo")
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.nome, "Nome Novo")

    def test_com_outro_administrador_ativo_o_rebaixamento_e_permitido(self):
        Usuario.objects.create_user(
            email="segundo@ufersa.edu.br", nome="Segundo Administrador", password="UmaSenhaForte!928",
            tipo_perfil=Usuario.Perfil.ADMINISTRADOR,
        )
        response = self.editar(self.admin, tipo_perfil=Usuario.Perfil.COMUM)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.administradores_ativos(), 1)

    def test_administrador_inativo_nao_conta_como_reserva(self):
        Usuario.objects.create_user(
            email="inativo2@ufersa.edu.br", nome="Administrador Inativo", password="UmaSenhaForte!928",
            tipo_perfil=Usuario.Perfil.ADMINISTRADOR, esta_ativo=False,
        )
        self.editar(self.admin, tipo_perfil=Usuario.Perfil.COMUM)
        self.assertEqual(self.administradores_ativos(), 1)

    def test_contas_comuns_continuam_editaveis(self):
        response = self.editar(self.comum, esta_ativo="")
        self.assertEqual(response.status_code, 302)
        self.comum.refresh_from_db()
        self.assertFalse(self.comum.esta_ativo)
