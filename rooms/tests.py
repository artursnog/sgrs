from datetime import date, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase
from django.urls import reverse

from bookings.models import Reserva

from .models import Equipamento, Sala


class AvailabilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_user(nome="Administrador", email="admin.rooms@example.com", password="senha-segura-teste", tipo_perfil="ADMINISTRADOR")
        cls.user = User.objects.create_user(nome="Pessoa em consulta", email="consulta@example.com", password="senha-segura-teste")
        cls.other = User.objects.create_user(nome="Beneficiário Sigiloso", email="sigiloso@example.com", password="senha-segura-teste")
        cls.room = Sala.objects.create(nome="Laboratório de Física", bloco="A", capacidade=30, descricao="Bancadas e ventilação natural.")
        cls.free = Sala.objects.create(nome="Sala Livre", bloco="A", capacidade=20)
        cls.unavailable = Sala.objects.create(nome="Sala em manutenção", bloco="B", capacidade=40, situacao="INDISPONIVEL")
        cls.equipment = Equipamento.objects.create(sala=cls.room, nome="Projetor", quantidade=1, estado_conservacao="DEFEITUOSO")
        cls.booking = Reserva.objects.create(sala=cls.room, usuario=cls.other, criada_por=cls.admin, data=date(2030, 3, 20), horario_inicio=time(10), horario_fim=time(11))
        cls.filters = {"data": "2030-03-20", "turno": "M"}

    def setUp(self):
        self.client.force_login(self.user)

    def test_ca02_statuses_and_visual_schedule(self):
        response = self.client.get(reverse("rooms:availability"), self.filters)
        self.assertEqual(response.status_code, 200)
        statuses = {item["sala"].pk: item["status"] for item in response.context["resultados"]}
        self.assertEqual(statuses, {self.room.pk: "OCUPADO", self.free.pk: "LIVRE", self.unavailable.pk: "INDISPONIVEL"})
        self.assertContains(response, "Legenda da agenda")
        # A reserva das 10:00 às 11:00 ocupa M4 (09:55–10:50) e M5 (10:50–11:45).
        cells = next(item["cells"] for item in response.context["resultados"] if item["sala"].pk == self.room.pk)
        self.assertEqual([cell["bloco"].codigo for cell in cells if cell["status"] == "OCUPADO"], ["M4", "M5"])
        self.assertContains(response, "09:55–10:50")
        self.assertContains(response, "Manhã (M)")

    def test_ca03_room_details_and_equipment(self):
        response = self.client.get(reverse("rooms:room_detail", args=[self.room.pk]), self.filters)
        self.assertContains(response, "Laboratório de Física")
        self.assertContains(response, "Bloco A")
        self.assertContains(response, "30 pessoas")
        self.assertContains(response, "Disponível")
        self.assertContains(response, "Projetor")
        self.assertContains(response, "Defeituoso")
        self.assertContains(response, "data=2030-03-20")

    def test_agenda_does_not_reveal_third_party_identity(self):
        response = self.client.get(reverse("rooms:availability"), self.filters)
        self.assertNotContains(response, self.other.email)
        self.assertNotContains(response, self.other.nome)
        self.assertNotContains(response, "Reservar esta sala")

    def test_other_turno_is_free(self):
        response = self.client.get(reverse("rooms:availability"), {**self.filters, "turno": "T"})
        status = next(item["status"] for item in response.context["resultados"] if item["sala"].pk == self.room.pk)
        self.assertEqual(status, "LIVRE")

    def test_ca09_cancelled_booking_frees_schedule(self):
        self.booking.status = "CANCELADA"
        self.booking.save()
        response = self.client.get(reverse("rooms:availability"), self.filters)
        status = next(item["status"] for item in response.context["resultados"] if item["sala"].pk == self.room.pk)
        self.assertEqual(status, "LIVRE")

    def test_filter_by_block_and_room(self):
        response = self.client.get(reverse("rooms:availability"), {**self.filters, "bloco": "A", "sala": self.free.pk})
        self.assertEqual([item["sala"] for item in response.context["resultados"]], [self.free])
        self.assertContains(response, "Nenhuma sala encontrada", count=0)

    def test_no_results_retains_filters(self):
        response = self.client.get(reverse("rooms:availability"), {**self.filters, "bloco": "B", "sala": self.free.pk})
        self.assertContains(response, "Nenhuma sala encontrada")
        self.assertEqual(response.context["form"]["data"].value(), "2030-03-20")

    def test_invalid_query_never_shows_free_results(self):
        for bad in ({"turno": "X"}, {"data": "31/02/2030"}):
            with self.subTest(bad=bad):
                response = self.client.get(reverse("rooms:availability"), {**self.filters, **bad})
                self.assertFalse(response.context["consulta_valida"])
                self.assertEqual(response.context["resultados"], [])

    def test_dia_inteiro_mostra_todos_os_blocos(self):
        response = self.client.get(reverse("rooms:availability"), {"data": "2030-03-20"})
        self.assertEqual([b.codigo for b in response.context["blocos"]][::5], ["M1", "T1", "N1"])
        self.assertEqual(len(response.context["blocos"]), 14)

    def test_bloco_livre_leva_ao_pedido_ja_preenchido(self):
        response = self.client.get(reverse("rooms:availability"), {**self.filters, "sala": self.free.pk})
        self.assertContains(response, f"/reservas/solicitar/?sala={self.free.pk}&amp;data=2030-03-20&amp;turno=M&amp;blocos=M3")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("rooms:availability"), {**self.filters, "sala": self.free.pk})
        self.assertContains(response, f"/reservas/nova/?sala={self.free.pk}&amp;data=2030-03-20&amp;turno=M&amp;blocos=M3")

    def test_blocos_que_ja_comecaram_aparecem_encerrados(self):
        from datetime import datetime
        from django.utils import timezone
        agora = timezone.make_aware(datetime(2030, 3, 20, 9, 0))
        with patch("rooms.views.timezone.localtime", return_value=agora):
            response = self.client.get(reverse("rooms:availability"), {**self.filters, "sala": self.free.pk})
        status = [cell["status"] for cell in response.context["resultados"][0]["cells"]]
        self.assertEqual(status, ["ENCERRADO", "ENCERRADO", "ENCERRADO", "LIVRE", "LIVRE"])
        self.assertContains(response, "Encerrado")

    def test_ca10_unavailable_room_displays_warning_and_inventory(self):
        Equipamento.objects.create(sala=self.unavailable, nome="Quadro branco", quantidade=1)
        response = self.client.get(reverse("rooms:room_detail", args=[self.unavailable.pk]))
        self.assertContains(response, "não aceita novas reservas")
        self.assertContains(response, "Quadro branco")

    def test_defective_equipment_does_not_block_room(self):
        response = self.client.get(reverse("rooms:availability"), {**self.filters, "turno": "T", "sala": self.room.pk})
        self.assertEqual(response.context["resultados"][0]["status"], "LIVRE")

    def test_database_failure_reports_unknown_availability(self):
        with patch("rooms.views._availability", side_effect=DatabaseError("connection lost")):
            response = self.client.get(reverse("rooms:availability"))
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "A disponibilidade das salas não foi calculada.", status_code=503)

    def test_anonymous_cannot_consult(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("rooms:availability")).status_code, 302)
        self.assertEqual(self.client.get(reverse("rooms:room_detail", args=[self.room.pk])).status_code, 302)


class RoomAdministrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_user(nome="Administrador", email="admin.crud@example.com", password="senha-segura-teste", tipo_perfil="ADMINISTRADOR")
        cls.user = User.objects.create_user(nome="Usuário comum", email="user.crud@example.com", password="senha-segura-teste")
        cls.room = Sala.objects.create(nome="Sala inicial", bloco="D", capacidade=20)
        cls.equipment = Equipamento.objects.create(sala=cls.room, nome="Ventilador", quantidade=2)

    def test_ca08_common_user_cannot_manage_rooms_or_inventory(self):
        self.client.force_login(self.user)
        routes = [("room_list", []), ("room_create", []), ("room_update", [self.room.pk]), ("room_delete", [self.room.pk]), ("equipment_create", [self.room.pk]), ("equipment_update", [self.equipment.pk]), ("equipment_delete", [self.equipment.pk])]
        for route, args in routes:
            with self.subTest(route=route):
                self.assertEqual(self.client.post(reverse(f"rooms:{route}", args=args), {"nome": "Tentativa"}).status_code, 403)
                self.assertEqual(self.client.get(reverse(f"rooms:{route}", args=args)).status_code, 403)
        self.room.refresh_from_db()
        self.assertEqual(self.room.nome, "Sala inicial")
        self.assertTrue(Equipamento.objects.filter(pk=self.equipment.pk).exists())

    def test_administrator_can_create_update_and_delete_unreferenced_room(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("rooms:room_create"), {"nome": "Nova sala", "bloco": "Z", "capacidade": 40, "situacao": "DISPONIVEL", "descricao": "Sala ampla"})
        self.assertEqual(response.status_code, 302)
        room = Sala.objects.get(nome="Nova sala")
        response = self.client.post(reverse("rooms:room_update", args=[room.pk]), {"nome": "Sala revisada", "bloco": "Z", "capacidade": 30, "situacao": "INDISPONIVEL"})
        self.assertEqual(response.status_code, 302)
        room.refresh_from_db()
        self.assertEqual(room.situacao, "INDISPONIVEL")
        self.assertEqual(self.client.get(reverse("rooms:room_delete", args=[room.pk])).status_code, 200)
        self.assertTrue(Sala.objects.filter(pk=room.pk).exists())
        self.assertEqual(self.client.post(reverse("rooms:room_delete", args=[room.pk])).status_code, 302)
        self.assertFalse(Sala.objects.filter(pk=room.pk).exists())

    def test_inventory_crud(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(reverse("rooms:equipment_create", args=[self.room.pk]), {"nome": "Computador", "quantidade": 5, "estado_conservacao": "BOM"}).status_code, 302)
        equipment = Equipamento.objects.get(nome="Computador")
        self.assertEqual(self.client.post(reverse("rooms:equipment_update", args=[equipment.pk]), {"nome": "Computador", "quantidade": 4, "estado_conservacao": "REGULAR"}).status_code, 302)
        equipment.refresh_from_db()
        self.assertEqual(equipment.quantidade, 4)
        self.assertEqual(equipment.estado_conservacao, "REGULAR")
        self.assertEqual(self.client.post(reverse("rooms:equipment_delete", args=[equipment.pk])).status_code, 302)
        self.assertFalse(Equipamento.objects.filter(pk=equipment.pk).exists())

    def test_room_with_booking_is_protected_from_deletion(self):
        Reserva.objects.create(sala=self.room, usuario=self.user, criada_por=self.admin, data=date(2030, 3, 20), horario_inicio=time(8), horario_fim=time(9))
        self.client.force_login(self.admin)
        response = self.client.post(reverse("rooms:room_delete", args=[self.room.pk]), follow=True)
        self.assertContains(response, "possui histórico de reservas")
        self.assertTrue(Sala.objects.filter(pk=self.room.pk).exists())

    def test_invalid_inventory_and_capacity_do_not_persist(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("rooms:room_create"), {"nome": "Inválida", "bloco": "Z", "capacidade": 0, "situacao": "DISPONIVEL"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Sala.objects.filter(nome="Inválida").exists())
        self.client.post(reverse("rooms:equipment_create", args=[self.room.pk]), {"nome": "Inválido", "quantidade": 0, "estado_conservacao": "BOM"})
        self.assertFalse(Equipamento.objects.filter(nome="Inválido").exists())
