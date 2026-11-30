"""Aceitação CA-04 a CA-10, privacidade e concorrência com PostgreSQL real.

TransactionTestCase abre transações independentes em conexões distintas: não
substitui o teste concorrente por mocks ou por SQLite.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, OperationalError, close_old_connections, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from rooms.models import Equipamento, Sala
from .models import EventoReserva, Notificacao, Reserva
from .services import approve_request, cancel_booking, encerrar_reservas_futuras, reject_request, request_booking, save_booking, withdraw_request


class BookingFixtures:
    def make_fixtures(self):
        User = get_user_model()
        self.admin = User.objects.create_user(email='admin@example.com', nome='Administrador', password='SenhaForte!2026', tipo_perfil='ADMINISTRADOR')
        self.admin2 = User.objects.create_user(email='admin2@example.com', nome='Outra administradora', password='SenhaForte!2026', tipo_perfil='ADMINISTRADOR')
        self.user = User.objects.create_user(email='user@example.com', nome='Responsável A', password='SenhaForte!2026')
        self.other = User.objects.create_user(email='other@example.com', nome='Responsável B', password='SenhaForte!2026')
        self.room = Sala.objects.create(nome='Laboratório 1', bloco='A', capacidade=30)
        self.room2 = Sala.objects.create(nome='Sala 2', bloco='B', capacidade=40)
        self.day = date(2027, 3, 10)

    def data(self, **overrides):
        result = {'sala': self.room, 'usuario': self.user, 'data': self.day, 'horario_inicio': time(10), 'horario_fim': time(11)}
        result.update(overrides)
        return result

    def create_booking(self, **overrides):
        return save_booking(actor=self.admin, **self.data(**overrides))

    def post_data(self, blocos='M4', **overrides):
        """Dados do formulário; blocos='M3 M4' marca esses blocos (M4 = 09:55–10:50, sobrepõe a reserva padrão)."""
        codigos = blocos.split()
        result = {'sala': self.room.pk, 'usuario': self.user.pk, 'data': self.day.isoformat(), 'turno': codigos[0][0] if codigos else '', 'blocos': codigos}
        result.update(overrides)
        return result


class BookingRulesTests(BookingFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        # Os objetos compartilhados de TestCase são copiados por teste.
        fixtures = cls()
        fixtures.make_fixtures()
        for attr in ('admin', 'admin2', 'user', 'other', 'room', 'room2', 'day'):
            setattr(cls, attr, getattr(fixtures, attr))

    def test_ca04_admin_creates_one_booking_with_creator_and_timestamps(self):
        booking = self.create_booking()
        self.assertEqual(Reserva.objects.count(), 1)
        self.assertEqual(booking.criada_por, self.admin)
        self.assertEqual(booking.usuario, self.user)
        self.assertEqual(booking.status, Reserva.Status.ATIVA)
        self.assertIsNotNone(booking.criada_em)
        self.assertIsNotNone(booking.atualizada_em)

    def test_rn03_rejects_equal_and_reversed_end(self):
        for end in (time(10), time(9, 59)):
            with self.subTest(end=end), self.assertRaises(ValidationError):
                self.create_booking(horario_fim=end)
        self.assertFalse(Reserva.objects.exists())

    def test_ca05_overlapping_room_is_rejected(self):
        self.create_booking()
        with self.assertRaises(ValidationError):
            self.create_booking(usuario=self.other, horario_inicio=time(10, 30), horario_fim=time(11, 30))
        self.assertEqual(Reserva.objects.count(), 1)

    def test_ca06_same_user_in_another_room_is_rejected(self):
        self.create_booking()
        with self.assertRaises(ValidationError):
            self.create_booking(sala=self.room2, horario_inicio=time(10, 30), horario_fim=time(11, 30))
        self.assertEqual(Reserva.objects.count(), 1)

    def test_rn04_adjacent_intervals_are_allowed(self):
        self.create_booking()
        self.create_booking(horario_inicio=time(11), horario_fim=time(12))
        self.create_booking(horario_inicio=time(9), horario_fim=time(10))
        self.assertEqual(Reserva.objects.count(), 3)

    def test_different_dates_do_not_conflict(self):
        self.create_booking()
        self.create_booking(data=date(2027, 3, 11))
        self.assertEqual(Reserva.objects.count(), 2)

    def test_nested_and_identical_intervals_conflict(self):
        self.create_booking()
        for start, end in ((time(10), time(11)), (time(10, 10), time(10, 20)), (time(9), time(12))):
            with self.subTest(start=start, end=end), self.assertRaises(ValidationError):
                self.create_booking(usuario=self.other, horario_inicio=start, horario_fim=end)

    def test_ca09_cancel_releases_slot_and_preserves_history(self):
        booking = self.create_booking()
        cancel_booking(actor=self.admin, booking=booking)
        self.create_booking()
        self.assertEqual(Reserva.objects.count(), 2)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Reserva.Status.CANCELADA)
        self.assertEqual(booking.criada_por, self.admin)

    def test_cancel_is_idempotent_and_works_after_room_and_user_deactivation(self):
        booking = self.create_booking()
        Sala.objects.filter(pk=self.room.pk).update(situacao='INDISPONIVEL')
        get_user_model().objects.filter(pk=self.user.pk).update(esta_ativo=False)
        cancel_booking(actor=self.admin, booking=booking)
        cancel_booking(actor=self.admin, booking=booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Reserva.Status.CANCELADA)
        self.assertEqual(Reserva.objects.count(), 1)

    def test_ca10_unavailable_room_is_rejected_using_fresh_database_state(self):
        Sala.objects.filter(pk=self.room.pk).update(situacao='INDISPONIVEL')
        # self.room ainda contém o estado antigo: o serviço deve reler sob lock.
        with self.assertRaises(ValidationError):
            self.create_booking()
        self.assertFalse(Reserva.objects.exists())

    def test_defective_equipment_does_not_block_room(self):
        Equipamento.objects.create(sala=self.room, nome='Projetor', quantidade=1, estado_conservacao='DEFEITUOSO')
        self.create_booking()
        self.assertEqual(Reserva.objects.count(), 1)

    def test_inactive_beneficiary_is_rejected_using_fresh_database_state(self):
        get_user_model().objects.filter(pk=self.user.pk).update(esta_ativo=False)
        with self.assertRaises(ValidationError):
            self.create_booking()
        self.assertFalse(Reserva.objects.exists())

    def test_service_requires_admin_independent_of_http(self):
        for actor in (self.user, self.other):
            with self.subTest(actor=actor.pk), self.assertRaises(PermissionDenied):
                save_booking(actor=actor, **self.data())
        booking = self.create_booking()
        with self.assertRaises(PermissionDenied):
            cancel_booking(actor=self.user, booking=booking)

    def test_service_reloads_actor_permissions(self):
        get_user_model().objects.filter(pk=self.admin.pk).update(esta_ativo=False)
        with self.assertRaises(PermissionDenied):
            self.create_booking()
        self.assertFalse(Reserva.objects.exists())

    def test_edit_changes_schedule_without_changing_creator(self):
        booking = self.create_booking()
        updated = save_booking(actor=self.admin2, booking=booking, **self.data(sala=self.room2, horario_inicio=time(12), horario_fim=time(13)))
        self.assertEqual(updated.pk, booking.pk)
        self.assertEqual(updated.sala, self.room2)
        self.assertEqual(updated.criada_por, self.admin)
        self.assertEqual(Reserva.objects.count(), 1)

    def test_edit_conflict_keeps_original_booking_unchanged(self):
        booking = self.create_booking()
        self.create_booking(sala=self.room2, usuario=self.other)
        with self.assertRaises(ValidationError):
            save_booking(actor=self.admin, booking=booking, **self.data(sala=self.room2))
        booking.refresh_from_db()
        self.assertEqual(booking.sala, self.room)
        self.assertEqual(booking.horario_inicio, time(10))

    def test_canceled_booking_cannot_be_reactivated_by_stale_edit(self):
        booking = self.create_booking()
        cancel_booking(actor=self.admin, booking=booking)
        with self.assertRaises(ValidationError):
            save_booking(actor=self.admin, booking=booking, **self.data(horario_inicio=time(12), horario_fim=time(13)))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Reserva.Status.CANCELADA)

    def test_service_rejects_mass_assignment_of_status_or_creator(self):
        for extra in ({'status': 'CANCELADA'}, {'criada_por': self.other}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                save_booking(actor=self.admin, **self.data(), **extra)
        self.assertFalse(Reserva.objects.exists())

    def test_database_rejects_room_conflict_even_without_model_validation(self):
        self.create_booking()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reserva.objects.bulk_create([Reserva(criada_por=self.admin, **self.data(usuario=self.other))])
        self.assertEqual(Reserva.objects.count(), 1)

    def test_database_rejects_user_conflict_even_without_model_validation(self):
        self.create_booking()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reserva.objects.bulk_create([Reserva(criada_por=self.admin, **self.data(sala=self.room2))])
        self.assertEqual(Reserva.objects.count(), 1)

    def test_database_rejects_invalid_interval_even_without_model_validation(self):
        with self.assertRaises(DatabaseError), transaction.atomic():
            Reserva.objects.bulk_create([Reserva(criada_por=self.admin, **self.data(horario_fim=time(10)))])
        self.assertFalse(Reserva.objects.exists())

    def test_database_prevents_reactivating_canceled_conflict(self):
        canceled = self.create_booking()
        cancel_booking(actor=self.admin, booking=canceled)
        self.create_booking()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reserva.objects.filter(pk=canceled.pk).update(status='ATIVA')
        canceled.refresh_from_db()
        self.assertEqual(canceled.status, 'CANCELADA')

    def test_referenced_room_and_users_cannot_be_deleted(self):
        self.create_booking()
        for obj in (self.room, self.user, self.admin):
            with self.subTest(model=type(obj).__name__), self.assertRaises(ProtectedError):
                obj.delete()

    def test_database_failure_rolls_back_the_whole_insert(self):
        original_save = Reserva.save

        def fail_after_insert(instance, *args, **kwargs):
            original_save(instance, *args, **kwargs)
            raise DatabaseError('Falha simulada após INSERT')

        with patch.object(Reserva, 'save', fail_after_insert), self.assertRaises(DatabaseError):
            self.create_booking()
        self.assertFalse(Reserva.objects.exists())


class BookingViewsTests(BookingFixtures, TestCase):
    def setUp(self):
        self.make_fixtures()

    def test_ca04_admin_post_creates_booking(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('bookings:booking_create'), self.post_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Reserva.objects.count(), 1)
        self.assertEqual(Reserva.objects.get().criada_por, self.admin)

    def test_ca05_conflict_returns_form_and_no_extra_booking(self):
        self.create_booking()
        self.client.force_login(self.admin)
        response = self.client.post(reverse('bookings:booking_create'), self.post_data(usuario=self.other.pk))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertEqual(Reserva.objects.count(), 1)

    def test_ca06_user_conflict_returns_form_and_no_extra_booking(self):
        self.create_booking()
        self.client.force_login(self.admin)
        response = self.client.post(reverse('bookings:booking_create'), self.post_data(sala=self.room2.pk))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertEqual(Reserva.objects.count(), 1)

    def test_ca08_common_user_cannot_write_by_direct_requests(self):
        booking = self.create_booking()
        self.client.force_login(self.user)
        targets = [reverse('bookings:booking_create'), reverse('bookings:booking_update', args=[booking.pk]), reverse('bookings:booking_cancel', args=[booking.pk])]
        for target in targets:
            for method in ('get', 'post'):
                with self.subTest(url=target, method=method):
                    response = getattr(self.client, method)(target, self.post_data())
                    self.assertEqual(response.status_code, 403)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'ATIVA')
        self.assertEqual(Reserva.objects.count(), 1)

    def test_common_user_only_lists_own_bookings_and_other_detail_is_404(self):
        own = self.create_booking()
        other = self.create_booking(sala=self.room2, usuario=self.other)
        self.client.force_login(self.user)
        listing = self.client.get(reverse('bookings:booking_list'))
        self.assertEqual(listing.status_code, 200)
        self.assertNotContains(listing, self.other.email)
        self.assertNotContains(listing, self.other.nome)
        self.assertEqual(self.client.get(reverse('bookings:booking_detail', args=[own.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('bookings:booking_detail', args=[other.pk])).status_code, 404)

    def test_admin_can_open_all_booking_details(self):
        booking = self.create_booking(usuario=self.other)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('bookings:booking_detail', args=[booking.pk])).status_code, 200)

    def test_anonymous_user_redirected_to_login(self):
        response = self.client.post(reverse('bookings:booking_create'), self.post_data())
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('login'), response.url)
        self.assertFalse(Reserva.objects.exists())

    def test_cancel_get_is_confirmation_and_only_post_cancels(self):
        booking = self.create_booking()
        self.client.force_login(self.admin)
        url = reverse('bookings:booking_cancel', args=[booking.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'ATIVA')
        self.assertEqual(self.client.post(url).status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'CANCELADA')

    def test_csrf_required_for_booking_write(self):
        secured_client = Client(enforce_csrf_checks=True)
        secured_client.force_login(self.admin)
        self.assertEqual(secured_client.post(reverse('bookings:booking_create'), self.post_data()).status_code, 403)
        self.assertFalse(Reserva.objects.exists())

    def test_ca10_unavailable_room_post_is_blocked(self):
        self.room.situacao = 'INDISPONIVEL'
        self.room.save()
        self.client.force_login(self.admin)
        response = self.client.post(reverse('bookings:booking_create'), self.post_data())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertFalse(Reserva.objects.exists())

    def test_failed_persistence_shows_error_and_no_booking(self):
        self.client.force_login(self.admin)
        with patch('bookings.views.save_booking', side_effect=DatabaseError('Falha simulada')):
            response = self.client.post(reverse('bookings:booking_create'), self.post_data())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Falha temporária')
        self.assertFalse(Reserva.objects.exists())


class BookingConcurrencyTests(BookingFixtures, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.make_fixtures()

    def run_race(self, *, same_user, raw=False):
        """Dois workers, duas conexões e um ponto de partida simultâneo."""
        self.assertEqual(connection.vendor, 'postgresql', 'Concorrência exige PostgreSQL real.')
        barrier = Barrier(2, timeout=5)
        room_ids = [self.room.pk, self.room2.pk] if same_user else [self.room.pk] * 2
        user_ids = [self.user.pk] * 2 if same_user else [self.user.pk, self.other.pk]
        actor_ids = [self.admin.pk, self.admin2.pk]

        def worker(index):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                    cursor.execute("SET statement_timeout = '8s'")
                actor = get_user_model().objects.get(pk=actor_ids[index])
                user = get_user_model().objects.get(pk=user_ids[index])
                room = Sala.objects.get(pk=room_ids[index])
                barrier.wait()
                values = self.data(sala=room, usuario=user)
                if raw:
                    with transaction.atomic():
                        Reserva.objects.bulk_create([Reserva(criada_por=actor, **values)])
                else:
                    save_booking(actor=actor, **values)
                return 'created'
            except (ValidationError, IntegrityError):
                return 'rejected'
            except OperationalError as error:
                # Exclusões concorrentes sem o serviço podem causar deadlock;
                # PostgreSQL aborta uma transação, preservando a integridade.
                # Não aceitar timeout/conexão quebrada como sucesso do teste.
                if raw and getattr(error.__cause__, 'sqlstate', None) == '40P01':
                    return 'rejected'
                raise
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(worker, i) for i in range(2)]
            outcomes = [future.result(timeout=15) for future in futures]
        self.assertCountEqual(outcomes, ['created', 'rejected'])
        self.assertEqual(Reserva.objects.filter(status='ATIVA').count(), 1)

    def test_ca07_concurrent_service_requests_same_room(self):
        self.run_race(same_user=False)

    def test_ca07_concurrent_service_requests_same_user_different_rooms(self):
        self.run_race(same_user=True)

    def test_database_exclusion_survives_concurrent_raw_inserts_same_room(self):
        self.run_race(same_user=False, raw=True)

    def test_database_exclusion_survives_concurrent_raw_inserts_same_user(self):
        self.run_race(same_user=True, raw=True)


class BookingAuditTests(BookingFixtures, TestCase):
    """RF-14: identificação do responsável e data/hora de inclusões, alterações e cancelamentos."""

    def setUp(self):
        self.make_fixtures()

    def test_rf14_criacao_registra_autor_e_valores(self):
        booking = self.create_booking()
        event = booking.eventos.get()
        self.assertEqual((event.operacao, event.responsavel), ('CRIACAO', self.admin))
        self.assertIsNotNone(event.momento)
        self.assertEqual(event.detalhes['horario_inicio'], '10:00')
        self.assertIn('Laboratório 1', event.detalhes['sala'])

    def test_rf14_alteracao_registra_quem_alterou_e_o_que_mudou(self):
        booking = self.create_booking()
        save_booking(actor=self.admin2, booking=booking, **self.data(horario_fim=time(12), sala=self.room2))
        event = booking.eventos.get(operacao='ALTERACAO')
        self.assertEqual(event.responsavel, self.admin2)
        self.assertEqual(set(event.detalhes), {'sala', 'horario_fim'})
        self.assertEqual(event.detalhes['horario_fim'], {'de': '11:00', 'para': '12:00'})
        booking.refresh_from_db()
        self.assertEqual(booking.criada_por, self.admin)

    def test_rf14_cancelamento_registra_quem_cancelou_uma_unica_vez(self):
        booking = self.create_booking()
        cancel_booking(actor=self.admin2, booking=booking)
        cancel_booking(actor=self.admin, booking=booking)
        events = booking.eventos.filter(operacao='CANCELAMENTO')
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.get().responsavel, self.admin2)

    def test_rf14_operacao_rejeitada_nao_deixa_evento(self):
        self.create_booking()
        with self.assertRaises(ValidationError):
            self.create_booking(usuario=self.other, horario_inicio=time(10, 30), horario_fim=time(11, 30))
        self.assertEqual(EventoReserva.objects.count(), 1)

    def test_rf14_falha_ao_gravar_evento_desfaz_a_reserva(self):
        with patch('bookings.services.EventoReserva.objects.create', side_effect=DatabaseError('falha')):
            with self.assertRaises(DatabaseError):
                self.create_booking()
        self.assertEqual(Reserva.objects.count(), 0)

    def test_rf14_historico_aparece_so_para_administradores(self):
        booking = self.create_booking()
        cancel_booking(actor=self.admin2, booking=booking)
        url = reverse('bookings:booking_detail', args=[booking.pk])
        self.client.force_login(self.admin)
        response = self.client.get(url)
        self.assertContains(response, 'Histórico de operações')
        self.assertContains(response, 'Outra administradora')
        self.client.force_login(self.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Histórico de operações')
        self.assertNotContains(response, 'Outra administradora')

    def test_rf14_evento_impede_apagar_a_reserva(self):
        booking = self.create_booking()
        with self.assertRaises(ProtectedError):
            booking.delete()


class BookingValidDateTests(BookingFixtures, TestCase):
    """O administrador reserva qualquer data válida: o início só não pode já ter passado."""

    def setUp(self):
        self.make_fixtures()
        # "Agora" fixo: 10/03/2027 14:30.
        patcher = patch('bookings.models.timezone.localtime', return_value=datetime(2027, 3, 10, 14, 30))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_data_anterior_a_hoje_e_rejeitada(self):
        with self.assertRaises(ValidationError) as ctx:
            self.create_booking(data=date(2027, 3, 9))
        self.assertIn('data', ctx.exception.message_dict)
        self.assertEqual(Reserva.objects.count(), 0)

    def test_hoje_com_inicio_que_ja_passou_e_rejeitado(self):
        with self.assertRaises(ValidationError) as ctx:
            self.create_booking(horario_inicio=time(14), horario_fim=time(15))
        self.assertIn('horario_inicio', ctx.exception.message_dict)

    def test_administrador_reserva_para_daqui_a_pouco_sem_antecedencia_minima(self):
        self.create_booking(horario_inicio=time(14, 30), horario_fim=time(15))
        self.create_booking(usuario=self.other, horario_inicio=time(16), horario_fim=time(17))
        self.assertEqual(Reserva.objects.count(), 2)

    def test_data_futura_e_aceita(self):
        self.create_booking(data=date(2027, 3, 11), horario_inicio=time(8), horario_fim=time(9))
        self.assertEqual(Reserva.objects.count(), 1)

    def test_reserva_antiga_nao_pode_ser_alterada_mas_pode_ser_cancelada(self):
        old = Reserva.objects.create(sala=self.room, usuario=self.user, data=date(2027, 3, 1), horario_inicio=time(10), horario_fim=time(11), criada_por=self.admin)
        with self.assertRaises(ValidationError):
            save_booking(actor=self.admin, booking=old, **self.data(data=date(2027, 3, 1), horario_fim=time(12)))
        cancel_booking(actor=self.admin, booking=old)
        old.refresh_from_db()
        self.assertEqual(old.status, 'CANCELADA')

    def test_formulario_mostra_o_erro_e_nao_grava(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('bookings:booking_create'), self.post_data(data='2020-01-01'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'já passou')
        self.assertEqual(Reserva.objects.count(), 0)


class BookingRequestTests(BookingFixtures, TestCase):
    """Autosserviço: usuário comum solicita com 12 h de antecedência; administrador decide."""

    def setUp(self):
        self.make_fixtures()
        # "Agora" fixo: 09/03/2027 08:00. self.day é 10/03/2027; o limite de 12 h é 09/03 às 20:00.
        for target in ('bookings.models.timezone.localtime', 'bookings.services.timezone.localtime'):
            patcher = patch(target, return_value=datetime(2027, 3, 9, 8, 0))
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, actor=None, **overrides):
        data = self.data(**overrides)
        data.pop('usuario')
        return request_booking(actor=actor or self.user, **data)

    # ----- regras do pedido -----
    def test_pedido_fica_pendente_em_nome_do_solicitante(self):
        booking = self.ask()
        self.assertEqual((booking.status, booking.usuario, booking.criada_por), ('PENDENTE', self.user, self.user))
        event = booking.eventos.get()
        self.assertEqual((event.operacao, event.responsavel), ('SOLICITACAO', self.user))

    def test_pedido_com_menos_de_12_horas_e_rejeitado(self):
        with self.assertRaises(ValidationError) as ctx:
            self.ask(data=date(2027, 3, 9), horario_inicio=time(19, 59), horario_fim=time(21))
        self.assertIn('12 horas', str(ctx.exception))
        self.assertEqual(Reserva.objects.count(), 0)

    def test_pedido_exatamente_com_12_horas_e_aceito(self):
        self.ask(data=date(2027, 3, 9), horario_inicio=time(20), horario_fim=time(21))
        self.assertEqual(Reserva.objects.count(), 1)

    def test_pedido_em_data_passada_e_rejeitado(self):
        with self.assertRaises(ValidationError):
            self.ask(data=date(2027, 3, 8))

    def test_administrador_continua_sem_exigencia_de_antecedencia(self):
        self.create_booking(data=date(2027, 3, 9), horario_inicio=time(9), horario_fim=time(10))
        self.assertEqual(Reserva.objects.filter(status='ATIVA').count(), 1)

    def test_pedido_em_sala_indisponivel_e_rejeitado(self):
        Sala.objects.filter(pk=self.room.pk).update(situacao='INDISPONIVEL')
        with self.assertRaises(ValidationError):
            self.ask()

    def test_pedido_sobre_reserva_ativa_da_sala_e_rejeitado(self):
        self.create_booking(usuario=self.other)
        with self.assertRaises(ValidationError):
            self.ask(horario_inicio=time(10, 30), horario_fim=time(11, 30))

    def test_pedido_duplicado_do_mesmo_usuario_e_rejeitado(self):
        self.ask()
        with self.assertRaises(ValidationError):
            self.ask(sala=self.room2, horario_inicio=time(10, 30), horario_fim=time(11, 30))

    def test_conta_inativa_nao_solicita(self):
        get_user_model().objects.filter(pk=self.user.pk).update(esta_ativo=False)
        with self.assertRaises(PermissionDenied):
            self.ask()

    # ----- agenda -----
    def test_pedido_pendente_nao_ocupa_a_agenda(self):
        self.ask()
        self.client.force_login(self.other)
        response = self.client.get(reverse('rooms:availability'), {'data': self.day.isoformat(), 'turno': 'M', 'sala': self.room.pk})
        self.assertEqual(response.context['resultados'][0]['status'], 'LIVRE')
        # Dois usuários podem pedir o mesmo horário; só um será aprovado.
        self.ask(actor=self.other)
        self.assertEqual(Reserva.objects.filter(status='PENDENTE').count(), 2)

    # ----- decisão -----
    def test_aprovacao_ativa_a_reserva_e_registra_quem_aprovou(self):
        booking = self.ask()
        approved = approve_request(actor=self.admin, booking=booking)
        self.assertEqual(approved.status, 'ATIVA')
        event = booking.eventos.get(operacao='APROVACAO')
        self.assertEqual(event.responsavel, self.admin)

    def test_segunda_aprovacao_para_o_mesmo_horario_e_recusada_por_conflito(self):
        first, second = self.ask(), self.ask(actor=self.other)
        approve_request(actor=self.admin, booking=first)
        with self.assertRaises(ValidationError):
            approve_request(actor=self.admin, booking=second)
        second.refresh_from_db()
        self.assertEqual(second.status, 'PENDENTE')
        self.assertFalse(second.eventos.filter(operacao='APROVACAO').exists())

    def test_aprovacao_revalida_sala_que_ficou_indisponivel(self):
        booking = self.ask()
        Sala.objects.filter(pk=self.room.pk).update(situacao='INDISPONIVEL')
        with self.assertRaises(ValidationError):
            approve_request(actor=self.admin, booking=booking)

    def test_recusa_encerra_o_pedido_sem_ocupar_a_agenda(self):
        booking = reject_request(actor=self.admin, booking=self.ask())
        self.assertEqual(booking.status, 'RECUSADA')
        self.assertEqual(booking.eventos.get(operacao='RECUSA').responsavel, self.admin)
        self.create_booking(usuario=self.other)

    def test_pedido_decidido_nao_pode_ser_decidido_de_novo(self):
        booking = self.ask()
        reject_request(actor=self.admin, booking=booking)
        with self.assertRaises(ValidationError):
            approve_request(actor=self.admin, booking=booking)
        with self.assertRaises(ValidationError):
            cancel_booking(actor=self.admin, booking=booking)

    def test_usuario_comum_nao_aprova_nem_recusa(self):
        booking = self.ask()
        for action in (approve_request, reject_request):
            with self.assertRaises(PermissionDenied):
                action(actor=self.user, booking=booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'PENDENTE')

    def test_solicitante_desiste_do_proprio_pedido_mas_nao_do_alheio(self):
        mine, theirs = self.ask(), self.ask(actor=self.other)
        with self.assertRaises(PermissionDenied):
            withdraw_request(actor=self.user, booking=theirs)
        self.assertEqual(withdraw_request(actor=self.user, booking=mine).status, 'CANCELADA')

    def test_solicitante_nao_cancela_reserva_ja_aprovada(self):
        booking = self.ask()
        approve_request(actor=self.admin, booking=booking)
        with self.assertRaises(ValidationError):
            withdraw_request(actor=self.user, booking=booking)

    def test_pedido_pendente_nao_e_editavel_pelo_administrador(self):
        booking = self.ask()
        with self.assertRaises(ValidationError):
            save_booking(actor=self.admin, booking=booking, **self.data(horario_fim=time(12)))

    # ----- HTTP -----
    def test_http_usuario_comum_envia_pedido_e_ve_na_propria_lista(self):
        self.client.force_login(self.user)
        data = self.post_data()
        data.pop('usuario')
        response = self.client.post(reverse('bookings:booking_request'), data, follow=True)
        self.assertContains(response, 'Aguardando aprovação')
        booking = Reserva.objects.get()
        self.assertEqual((booking.usuario, booking.status), (self.user, 'PENDENTE'))
        self.assertContains(self.client.get(reverse('bookings:booking_list')), 'Aguardando aprovação')

    def test_http_campo_usuario_forjado_e_ignorado(self):
        self.client.force_login(self.user)
        self.client.post(reverse('bookings:booking_request'), self.post_data(usuario=self.other.pk, status='ATIVA'))
        booking = Reserva.objects.get()
        self.assertEqual((booking.usuario, booking.status), (self.user, 'PENDENTE'))

    def test_http_erro_de_antecedencia_aparece_no_formulario(self):
        self.client.force_login(self.user)
        data = self.post_data(data='2027-03-09', blocos='T1')
        response = self.client.post(reverse('bookings:booking_request'), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'pelo menos 12 horas de antecedência')
        self.assertEqual(Reserva.objects.count(), 0)

    def test_http_anonimo_e_comum_nao_decidem_pedidos(self):
        booking = self.ask()
        urls = [reverse(f'bookings:booking_{name}', args=[booking.pk]) for name in ('approve', 'reject')]
        for url in urls:
            self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(self.user)
        for url in urls:
            self.assertEqual(self.client.post(url).status_code, 403)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'PENDENTE')

    def test_http_decisao_exige_post(self):
        booking = self.ask()
        self.client.force_login(self.admin)
        for name in ('approve', 'reject', 'withdraw'):
            self.assertEqual(self.client.get(reverse(f'bookings:booking_{name}', args=[booking.pk])).status_code, 405)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'PENDENTE')

    def test_http_desistir_de_pedido_alheio_responde_404(self):
        theirs = self.ask(actor=self.other)
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse('bookings:booking_withdraw', args=[theirs.pk])).status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.status, 'PENDENTE')

    def test_http_administrador_aprova_pela_tela_e_ve_o_aviso_de_pendentes(self):
        booking = self.ask()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('bookings:booking_list')), '1 solicitação aguardando aprovação')
        self.assertContains(self.client.get(reverse('bookings:booking_detail', args=[booking.pk])), 'Aprovar solicitação')
        response = self.client.post(reverse('bookings:booking_approve', args=[booking.pk]), follow=True)
        self.assertContains(response, 'aprovada')
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'ATIVA')

    def test_http_conflito_na_aprovacao_mostra_mensagem_e_mantem_pendente(self):
        first, second = self.ask(), self.ask(actor=self.other)
        self.client.force_login(self.admin)
        self.client.post(reverse('bookings:booking_approve', args=[first.pk]))
        response = self.client.post(reverse('bookings:booking_approve', args=[second.pk]), follow=True)
        self.assertContains(response, 'já possui reserva ativa')
        second.refresh_from_db()
        self.assertEqual(second.status, 'PENDENTE')

    def test_http_administrador_e_redirecionado_para_nova_reserva(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('bookings:booking_request') + '?sala=1')
        self.assertRedirects(response, reverse('bookings:booking_create') + '?sala=1')

    def test_http_filtro_por_situacao_lista_todas_as_opcoes(self):
        self.ask()
        self.client.force_login(self.admin)
        response = self.client.get(reverse('bookings:booking_list'), {'status': 'PENDENTE'})
        self.assertContains(response, '<option value="ATIVA"', html=False)
        self.assertContains(response, '<option value="PENDENTE" selected', html=False)
        self.assertEqual(len(response.context['bookings']), 1)


class TimeBlockTests(BookingFixtures, TestCase):
    """Escolha do horário pelos blocos da UFERSA (M1–M5, T1–T5, N1–N4)."""

    def setUp(self):
        self.make_fixtures()
        patcher = patch('bookings.models.timezone.localtime', return_value=datetime(2026, 11, 28, 14, 34))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.admin)

    def criar(self, **kwargs):
        return self.client.post(reverse('bookings:booking_create'), self.post_data(**kwargs))

    def test_tabela_de_blocos_no_lugar_dos_campos_de_hora(self):
        response = self.client.get(reverse('bookings:booking_create'))
        self.assertNotContains(response, 'name="horario_inicio"')
        self.assertContains(response, 'name="turno"')
        for codigo in ('M1', 'M5', 'T1', 'T5', 'N1', 'N4'):
            self.assertContains(response, f'value="{codigo}"')
        self.assertContains(response, '09:55–10:50')

    def test_blocos_seguidos_viram_um_intervalo(self):
        self.criar(blocos='M3 M4 M5')
        booking = Reserva.objects.get()
        self.assertEqual((booking.horario_inicio, booking.horario_fim), (time(8, 50), time(11, 45)))
        self.assertEqual(booking.horario_ufersa, 'M345')

    def test_blocos_separados_sao_recusados(self):
        response = self.criar(blocos='M1 M3')
        self.assertContains(response, 'Selecione blocos seguidos')
        self.assertEqual(Reserva.objects.count(), 0)

    def test_blocos_de_turnos_diferentes_sao_recusados(self):
        response = self.criar(blocos='M5 T1', turno='M')
        self.assertContains(response, 'não pertencem ao turno escolhido')
        self.assertEqual(Reserva.objects.count(), 0)

    def test_sem_bloco_marcado(self):
        response = self.criar(blocos='', turno='M')
        self.assertContains(response, 'Selecione ao menos um bloco')
        self.assertEqual(Reserva.objects.count(), 0)

    def test_bloco_inexistente_e_recusado(self):
        response = self.criar(blocos='M9')
        self.assertTrue(response.context['form'].errors['blocos'])
        self.assertEqual(Reserva.objects.count(), 0)

    def test_inicio_que_ja_passou_aparece_nos_blocos(self):
        # Hoje às 14:34: M5 (10:50) já passou; T5 (16:50) ainda não.
        response = self.criar(data='2026-11-28', blocos='M5')
        self.assertContains(response, 'O início da reserva já passou')
        self.criar(data='2026-11-28', blocos='T5')
        self.assertEqual(Reserva.objects.get().horario_ufersa, 'T5')

    def test_conflito_com_reserva_fora_dos_blocos_e_detectado(self):
        self.create_booking()  # 10:00–11:00, horário antigo que não segue os blocos
        response = self.criar(usuario=self.other.pk, blocos='M5')  # 10:50–11:45
        self.assertContains(response, 'A sala já possui reserva ativa de 10:00 a 11:00')
        self.assertEqual(Reserva.objects.count(), 1)

    def test_edicao_pre_seleciona_os_blocos_da_reserva(self):
        self.criar(blocos='T2 T3')
        response = self.client.get(reverse('bookings:booking_update', args=[Reserva.objects.get().pk]))
        self.assertEqual(response.context['form'].initial['blocos'], ['T2', 'T3'])
        self.assertContains(response, 'value="T2" id="id_blocos_T2" autocomplete="off" checked')

    def test_link_com_horario_pre_seleciona_os_blocos(self):
        url = reverse('bookings:booking_create') + '?data=2026-11-30&horario_inicio=13:00&horario_fim=14:50'
        self.assertEqual(self.client.get(url).context['form'].initial['blocos'], ['T1', 'T2'])

    def test_ocupacao_informa_blocos_ocupados_sem_dados_pessoais(self):
        self.create_booking()  # 10:00–11:00 ocupa M4 e M5
        response = self.client.get(reverse('bookings:block_occupancy'), {'sala': self.room.pk, 'data': '10/03/2027'})
        self.assertEqual(response.json()['ocupados'], ['M4', 'M5'])
        self.assertNotContains(response, self.user.email)

    def test_ocupacao_ignora_a_propria_reserva_em_edicao(self):
        booking = self.create_booking()
        response = self.client.get(reverse('bookings:block_occupancy'), {'sala': self.room.pk, 'data': '2027-03-10', 'exceto': booking.pk})
        self.assertEqual(response.json()['ocupados'], [])

    def test_ocupacao_exige_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse('bookings:block_occupancy')).status_code, 302)


class DateFormatTests(BookingFixtures, TestCase):
    """Data sempre em dd/mm/aaaa, independente do idioma do navegador."""

    def setUp(self):
        self.make_fixtures()
        patcher = patch('bookings.models.timezone.localtime', return_value=datetime(2026, 11, 28, 14, 34))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.admin)

    def test_campos_de_data_nao_usam_o_formato_do_navegador(self):
        for url in (reverse('bookings:booking_create'), reverse('rooms:availability')):
            response = self.client.get(url)
            self.assertNotContains(response, 'type="date"')
            self.assertContains(response, 'placeholder="dd/mm/aaaa"')

    def test_aceita_data_com_barras_sem_barras_e_iso(self):
        for data, bloco in (('30/11/2026', 'M1'), ('30112026', 'M2'), ('2026-11-30', 'M3')):
            self.client.post(reverse('bookings:booking_create'), self.post_data(data=data, blocos=bloco))
        self.assertEqual(set(Reserva.objects.values_list('data', flat=True)), {date(2026, 11, 30)})
        self.assertEqual(Reserva.objects.count(), 3)

    def test_data_no_formato_americano_e_recusada_com_mensagem_clara(self):
        response = self.client.post(reverse('bookings:booking_create'), self.post_data(data='11/30/2026'))
        self.assertContains(response, 'formato dd/mm/aaaa')
        self.assertEqual(Reserva.objects.count(), 0)

    def test_data_iso_vinda_do_link_aparece_como_dd_mm_aaaa(self):
        response = self.client.get(reverse('bookings:booking_create') + '?data=2026-11-30')
        self.assertContains(response, 'value="30/11/2026"')


class NotificationTests(BookingFixtures, TestCase):
    """O usuário é avisado no sistema quando algo acontece com a reserva dele."""

    def setUp(self):
        self.make_fixtures()
        patcher = patch('bookings.services.timezone.localtime', return_value=datetime(2027, 3, 9, 8, 0))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, **overrides):
        data = self.data(**overrides)
        data.pop('usuario')
        return request_booking(actor=self.user, **data)

    def avisos(self, user):
        return list(Notificacao.objects.filter(destinatario=user).values_list('tipo', flat=True))

    def test_aprovacao_avisa_o_solicitante(self):
        booking = self.ask()
        approve_request(actor=self.admin, booking=booking)
        self.assertEqual(self.avisos(self.user), ['APROVADA'])
        self.assertIn('foi aprovada', Notificacao.objects.get(destinatario=self.user).mensagem)

    def test_recusa_avisa_o_solicitante(self):
        reject_request(actor=self.admin, booking=self.ask())
        self.assertEqual(self.avisos(self.user), ['RECUSADA'])

    def test_novo_pedido_avisa_os_administradores_ativos(self):
        self.admin2.esta_ativo = False
        self.admin2.save()
        self.ask()
        self.assertEqual(self.avisos(self.admin), ['NOVA_SOLICITACAO'])
        self.assertEqual(self.avisos(self.admin2), [])
        self.assertEqual(self.avisos(self.user), [])

    def test_reserva_registrada_alterada_e_cancelada_pela_administracao(self):
        booking = self.create_booking()
        save_booking(actor=self.admin, booking=booking, **self.data(horario_fim=time(12)))
        cancel_booking(actor=self.admin, booking=booking)
        self.assertEqual(sorted(self.avisos(self.user)), ['ALTERADA', 'CANCELADA', 'REGISTRADA'])

    def test_desistencia_propria_nao_gera_aviso(self):
        withdraw_request(actor=self.user, booking=self.ask())
        self.assertEqual(self.avisos(self.user), [])

    def test_painel_mostra_e_fechar_esconde(self):
        approve_request(actor=self.admin, booking=self.ask())
        self.client.force_login(self.user)
        home = reverse('rooms:availability')
        self.assertContains(self.client.get(home), 'Solicitação aprovada')
        notificacao = Notificacao.objects.get(destinatario=self.user)
        response = self.client.post(reverse('bookings:notification_dismiss', args=[notificacao.pk]), {'next': home})
        self.assertRedirects(response, home, fetch_redirect_response=False)
        self.assertNotContains(self.client.get(home), 'Solicitação aprovada')
        # Continua no histórico, marcada como vista.
        self.assertContains(self.client.get(reverse('bookings:notification_list')), 'vista em')

    def test_abrir_a_reserva_marca_o_aviso_como_visto(self):
        booking = self.ask()
        approve_request(actor=self.admin, booking=booking)
        self.client.force_login(self.user)
        self.client.get(reverse('bookings:booking_detail', args=[booking.pk]))
        self.assertIsNotNone(Notificacao.objects.get(destinatario=self.user).lida_em)

    def test_marcar_todas_e_contador_do_menu(self):
        approve_request(actor=self.admin, booking=self.ask())
        reject_request(actor=self.admin, booking=self.ask(horario_inicio=time(14), horario_fim=time(15)))
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('bookings:notification_list')).context['notificacoes_total'], 2)
        self.client.post(reverse('bookings:notification_dismiss_all'))
        self.assertEqual(self.client.get(reverse('bookings:notification_list')).context['notificacoes_total'], 0)

    def test_nao_fecha_aviso_de_outra_pessoa(self):
        approve_request(actor=self.admin, booking=self.ask())
        self.client.force_login(self.other)
        notificacao = Notificacao.objects.get(destinatario=self.user)
        self.assertEqual(self.client.post(reverse('bookings:notification_dismiss', args=[notificacao.pk])).status_code, 404)
        self.assertIsNone(Notificacao.objects.get(pk=notificacao.pk).lida_em)

    def test_next_externo_e_ignorado(self):
        approve_request(actor=self.admin, booking=self.ask())
        self.client.force_login(self.user)
        notificacao = Notificacao.objects.get(destinatario=self.user)
        response = self.client.post(reverse('bookings:notification_dismiss', args=[notificacao.pk]), {'next': 'https://evil.example/'})
        self.assertRedirects(response, reverse('bookings:notification_list'), fetch_redirect_response=False)


class OrphanBookingTests(BookingFixtures, TestCase):
    """Sala indisponível, interditada ou conta desativada: confirmação, motivo e só o período afetado."""

    def setUp(self):
        self.make_fixtures()
        # Agora: 10/03/2027 12:00. Manhã de hoje já começou; tarde e dias seguintes são futuros.
        for alvo in ('bookings.services.timezone.localtime', 'rooms.models.timezone.localdate', 'rooms.views.timezone.localdate'):
            valor = datetime(2027, 3, 10, 12, 0) if alvo.endswith('localtime') else date(2027, 3, 10)
            patcher = patch(alvo, return_value=valor)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Já começou: criada direto no banco, pois o sistema não aceita registrar no passado.
        self.passada = Reserva.objects.create(sala=self.room, usuario=self.user, criada_por=self.admin, data=self.day, horario_inicio=time(8), horario_fim=time(9))
        self.futura = self.create_booking(horario_inicio=time(14), horario_fim=time(15))
        self.amanha = self.create_booking(data=date(2027, 3, 11))
        self.semestre = self.create_booking(data=date(2027, 6, 30))
        self.outra_sala = self.create_booking(sala=self.room2, usuario=self.other, data=date(2027, 3, 11))
        self.pedido = Reserva.objects.create(sala=self.room, usuario=self.other, criada_por=self.other, data=date(2027, 3, 12), horario_inicio=time(10), horario_fim=time(11), status='PENDENTE')
        Notificacao.objects.all().delete()
        self.client.force_login(self.admin)

    def status(self, *bookings):
        for booking in bookings:
            booking.refresh_from_db()
        return [booking.status for booking in bookings]

    def editar_sala(self, situacao, **extra):
        dados = {'nome': self.room.nome, 'bloco': 'A', 'capacidade': 30, 'descricao': '', 'situacao': situacao, **extra}
        return self.client.post(reverse('rooms:room_update', args=[self.room.pk]), dados, follow=True)

    def desativar(self, **extra):
        dados = {'nome': self.user.nome, 'email': self.user.email, 'tipo_perfil': 'COMUM', 'password1': '', 'password2': '', **extra}
        return self.client.post(reverse('accounts:user_update', args=[self.user.pk]), dados, follow=True)

    # ----- sala indisponível (tempo indeterminado) -----
    def test_sala_indisponivel_primeiro_lista_e_nao_muda_nada(self):
        response = self.editar_sala('INDISPONIVEL')
        self.assertContains(response, 'Esta mudança cancela 4 reserva(s)')
        self.assertContains(response, 'Responsável B')  # o pedido pendente aparece na lista
        self.assertContains(response, 'Informe o motivo')
        # Rótulos trocados no clean() precisam chegar à tela (o BoundField guarda o antigo).
        self.assertContains(response, 'Confirmo o cancelamento das 4 reserva(s)')
        self.assertContains(response, 'Motivo (enviado aos responsáveis)')
        self.room.refresh_from_db()
        self.assertEqual(self.room.situacao, 'DISPONIVEL')
        self.assertEqual(self.status(self.futura, self.pedido), ['ATIVA', 'PENDENTE'])

    def test_sala_indisponivel_sem_motivo_nao_confirma(self):
        self.editar_sala('INDISPONIVEL', confirmar_encerramento='on')
        self.assertEqual(self.status(self.futura), ['ATIVA'])

    def test_sala_indisponivel_confirmada_encerra_so_o_futuro_da_sala(self):
        response = self.editar_sala('INDISPONIVEL', confirmar_encerramento='on', motivo_encerramento='Reforma do telhado')
        self.assertContains(response, '4 reserva(s) futura(s) foram encerradas')
        self.assertEqual(self.status(self.passada, self.futura, self.amanha, self.semestre, self.pedido, self.outra_sala),
                         ['ATIVA', 'CANCELADA', 'CANCELADA', 'CANCELADA', 'RECUSADA', 'ATIVA'])
        evento = self.futura.eventos.last()
        self.assertEqual((evento.operacao, evento.responsavel, evento.detalhes), ('CANCELAMENTO', self.admin, {'motivo': 'sala indisponível — Reforma do telhado'}))
        self.assertEqual(self.futura.motivo_encerramento, 'sala indisponível — Reforma do telhado')
        avisos = Notificacao.objects.filter(destinatario=self.user)
        self.assertEqual(avisos.count(), 3)
        self.assertIn('Motivo: sala indisponível — Reforma do telhado.', avisos.first().mensagem)

    def test_editar_sala_sem_mudar_situacao_nao_pede_confirmacao(self):
        response = self.editar_sala('DISPONIVEL')
        self.assertNotContains(response, 'Esta mudança cancela')
        self.assertEqual(self.status(self.futura), ['ATIVA'])

    # ----- interdição por período -----
    def interditar(self, inicio, fim, **extra):
        dados = {'data_inicio': inicio, 'data_fim': fim, 'motivo': 'Manutenção do ar-condicionado', **extra}
        return self.client.post(reverse('rooms:room_block', args=[self.room.pk]), dados, follow=True)

    def test_interdicao_de_uma_semana_preserva_o_resto_do_semestre(self):
        response = self.interditar('11/03/2027', '17/03/2027')
        self.assertContains(response, 'Esta mudança cancela 2 reserva(s)')
        self.assertEqual(self.status(self.amanha, self.pedido), ['ATIVA', 'PENDENTE'])  # ainda não confirmou
        response = self.interditar('11/03/2027', '17/03/2027', confirmar_encerramento='on')
        self.assertContains(response, 'Sala interditada de 11/03/2027 a 17/03/2027. 2 reserva(s)')
        self.assertEqual(self.status(self.futura, self.amanha, self.pedido, self.semestre, self.outra_sala),
                         ['ATIVA', 'CANCELADA', 'RECUSADA', 'ATIVA', 'ATIVA'])
        self.room.refresh_from_db()
        self.assertEqual(self.room.situacao, 'DISPONIVEL')
        aviso = Notificacao.objects.get(destinatario=self.user)
        self.assertIn('Motivo: sala interditada de 11/03/2027 a 17/03/2027 — Manutenção do ar-condicionado.', aviso.mensagem)

    def test_interdicao_sem_reservas_no_periodo_nao_pede_confirmacao(self):
        response = self.interditar('20/03/2027', '25/03/2027')
        self.assertContains(response, 'Sala interditada de 20/03/2027 a 25/03/2027.')
        self.assertEqual(self.room.interdicoes.count(), 1)

    def test_sala_interditada_recusa_reserva_nova_no_periodo(self):
        self.interditar('20/03/2027', '25/03/2027')
        with self.assertRaises(ValidationError) as ctx:
            self.create_booking(data=date(2027, 3, 22))
        self.assertIn('interditada de 20/03/2027 a 25/03/2027', str(ctx.exception))
        self.create_booking(data=date(2027, 3, 26))  # fora do período, normal

    def test_interdicao_aparece_na_agenda_e_na_tabela_de_blocos(self):
        self.interditar('20/03/2027', '25/03/2027')
        response = self.client.get(reverse('rooms:availability'), {'data': '22/03/2027', 'turno': 'M', 'sala': self.room.pk})
        item = response.context['resultados'][0]
        self.assertEqual(item['status'], 'INDISPONIVEL')
        self.assertContains(response, 'Manutenção do ar-condicionado')
        ocupacao = self.client.get(reverse('bookings:block_occupancy'), {'sala': self.room.pk, 'data': '22/03/2027'}).json()
        self.assertEqual((len(ocupacao['ocupados']), ocupacao['sala_indisponivel']), (14, True))

    def test_interdicao_invalida(self):
        response = self.interditar('25/03/2027', '20/03/2027')
        self.assertContains(response, 'O último dia não pode ser antes do primeiro')
        response = self.interditar('01/03/2027', '05/03/2027')
        self.assertContains(response, 'não pode começar no passado')
        self.assertEqual(self.room.interdicoes.count(), 0)

    def test_encerrar_interdicao_libera_os_dias(self):
        self.interditar('20/03/2027', '25/03/2027')
        interdicao = self.room.interdicoes.get()
        self.client.post(reverse('rooms:room_unblock', args=[interdicao.pk]))
        self.create_booking(data=date(2027, 3, 22))

    def test_usuario_comum_nao_interdita(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('rooms:room_block', args=[self.room.pk])).status_code, 403)

    # ----- conta desativada -----
    def test_usuario_desativado_pede_confirmacao_e_encerra_so_o_futuro_dele(self):
        response = self.desativar()
        self.assertContains(response, 'Esta mudança cancela 3 reserva(s)')
        self.assertNotContains(response, 'Informe o motivo')  # motivo fixo
        self.user.refresh_from_db()
        self.assertTrue(self.user.esta_ativo)
        response = self.desativar(confirmar_encerramento='on')
        self.assertContains(response, '3 reserva(s) futura(s) desta conta foram encerradas')
        self.assertEqual(self.status(self.passada, self.futura, self.amanha, self.semestre, self.outra_sala, self.pedido),
                         ['ATIVA', 'CANCELADA', 'CANCELADA', 'CANCELADA', 'ATIVA', 'PENDENTE'])
        self.assertEqual(self.futura.eventos.last().detalhes, {'motivo': 'conta do responsável desativada.'})

    def test_horario_liberado_pode_ser_reservado_de_novo(self):
        encerrar_reservas_futuras(actor=self.admin, usuario=self.user, motivo='teste')
        self.create_booking(usuario=self.other, horario_inicio=time(14), horario_fim=time(15))
        self.assertEqual(Reserva.objects.filter(status='ATIVA', data=self.day, horario_inicio=time(14)).count(), 1)


class ReasonTests(BookingFixtures, TestCase):
    """Motivo do cancelamento e da recusa chega ao responsável."""

    def setUp(self):
        self.make_fixtures()
        patcher = patch('bookings.services.timezone.localtime', return_value=datetime(2027, 3, 9, 8, 0))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.admin)

    def test_cancelamento_com_motivo(self):
        booking = self.create_booking()
        self.client.post(reverse('bookings:booking_cancel', args=[booking.pk]), {'motivo': 'Sala cedida para a colação de grau'})
        booking.refresh_from_db()
        self.assertEqual(booking.motivo_encerramento, 'Sala cedida para a colação de grau')
        self.assertIn('Motivo: Sala cedida para a colação de grau.', Notificacao.objects.get(tipo='CANCELADA').mensagem)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('bookings:booking_detail', args=[booking.pk])), 'Motivo do cancelamento')

    def test_recusa_com_motivo(self):
        data = self.data()
        data.pop('usuario')
        booking = request_booking(actor=self.user, **data)
        self.client.post(reverse('bookings:booking_reject', args=[booking.pk]), {'motivo': 'Laboratório reservado para prova'})
        self.assertIn('Motivo: Laboratório reservado para prova.', Notificacao.objects.get(tipo='RECUSADA').mensagem)
        booking.refresh_from_db()
        self.assertEqual(booking.motivo_encerramento, 'Laboratório reservado para prova')

    def test_sem_motivo_a_mensagem_continua_clara(self):
        booking = self.create_booking()
        self.client.post(reverse('bookings:booking_cancel', args=[booking.pk]))
        mensagem = Notificacao.objects.get(tipo='CANCELADA').mensagem
        self.assertNotIn('Motivo', mensagem)
        self.assertEqual(booking.eventos.last().detalhes, {})


class DisplayTests(BookingFixtures, TestCase):
    """Datas legíveis no histórico e calendário nos campos de data."""

    def setUp(self):
        self.make_fixtures()
        self.client.force_login(self.admin)

    def test_historico_mostra_data_em_dd_mm_aaaa_e_na_ordem_dos_campos(self):
        booking = self.create_booking()
        save_booking(actor=self.admin, booking=booking, **self.data(data=date(2027, 3, 12)))
        criacao, alteracao = booking.eventos.all()
        self.assertEqual(criacao.linhas[0], 'Sala: Laboratório 1 · Bloco A')
        self.assertIn('Data: 10/03/2027', criacao.linhas)
        self.assertEqual(alteracao.linhas, ['Data: 10/03/2027 → 12/03/2027'])
        self.assertContains(self.client.get(reverse('bookings:booking_detail', args=[booking.pk])), 'Data: 10/03/2027')

    def test_campos_de_data_ligam_o_calendario(self):
        for url in (reverse('bookings:booking_create'), reverse('rooms:availability'), reverse('rooms:room_block', args=[self.room.pk])):
            response = self.client.get(url)
            self.assertContains(response, 'data-calendario')
            self.assertContains(response, 'core/calendario.js')
            self.assertContains(response, 'core/vendor/flatpickr/flatpickr.min.js')
            self.assertContains(response, 'core/vendor/flatpickr/l10n/pt.js')

    def test_calendario_apaga_dias_passados_so_onde_faz_sentido(self):
        with patch('bookings.forms.timezone.localdate', return_value=date(2027, 3, 9)):
            self.assertContains(self.client.get(reverse('bookings:booking_create')), 'data-min="2027-03-09"')
        # Na consulta de disponibilidade dá para olhar dias passados.
        self.assertNotContains(self.client.get(reverse('rooms:availability')), 'data-min')


class WeeklyRepeatTests(BookingFixtures, TestCase):
    """Reserva semanal: o administrador cria a mesma reserva toda semana até uma data."""

    def setUp(self):
        self.make_fixtures()  # self.day = 10/03/2027 (quarta-feira)
        self.client.force_login(self.admin)

    def criar(self, **extra):
        return self.client.post(reverse('bookings:booking_create'), self.post_data(**extra), follow=True)

    def test_cria_uma_reserva_por_semana_ate_a_data_final(self):
        response = self.criar(repetir_semanalmente='on', data_fim_repeticao='31/03/2027')
        self.assertContains(response, '4 reservas semanais registradas')
        datas = list(Reserva.objects.order_by('data').values_list('data', flat=True))
        self.assertEqual(datas, [date(2027, 3, 10), date(2027, 3, 17), date(2027, 3, 24), date(2027, 3, 31)])
        self.assertEqual(EventoReserva.objects.filter(operacao='CRIACAO').count(), 4)
        # Um único aviso para a série, não um por semana.
        self.assertEqual(Notificacao.objects.filter(destinatario=self.user).count(), 1)
        self.assertIn('4 reservas semanais', Notificacao.objects.get(destinatario=self.user).mensagem)

    def test_conflito_em_uma_semana_nao_grava_nenhuma(self):
        self.create_booking(data=date(2027, 3, 24), usuario=self.other)  # ocupa a sala na 3ª semana
        response = self.criar(repetir_semanalmente='on', data_fim_repeticao='31/03/2027')
        self.assertContains(response, 'Conflito na data 24/03/2027')
        self.assertEqual(Reserva.objects.count(), 1)

    def test_sem_repeticao_continua_criando_uma(self):
        self.criar(data_fim_repeticao='31/03/2027')  # caixa desmarcada: a data é ignorada
        self.assertEqual(Reserva.objects.count(), 1)

    def test_validacoes_da_repeticao(self):
        casos = [
            ({}, 'Informe até quando'),
            ({'data_fim_repeticao': '10/03/2027'}, 'terminar depois da data'),
            ({'data_fim_repeticao': '31/12/2027'}, 'no máximo 26 semanas'),
        ]
        for extra, mensagem in casos:
            with self.subTest(extra=extra):
                self.assertContains(self.criar(repetir_semanalmente='on', **extra), mensagem)
        self.assertEqual(Reserva.objects.count(), 0)

    def test_edicao_e_solicitacao_nao_oferecem_repeticao(self):
        booking = self.create_booking()
        self.assertNotContains(self.client.get(reverse('bookings:booking_update', args=[booking.pk])), 'Repetir toda semana')
        self.assertContains(self.client.get(reverse('bookings:booking_create')), 'Repetir toda semana')
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse('bookings:booking_request')), 'Repetir toda semana')


class BookingListFilterTests(BookingFixtures, TestCase):
    """Filtros da lista de reservas: situação, data, sala e responsável."""

    def setUp(self):
        self.make_fixtures()
        self.a = self.create_booking()
        self.b = self.create_booking(sala=self.room2, usuario=self.other, data=date(2027, 3, 11))
        self.c = self.create_booking(data=date(2027, 3, 12), horario_inicio=time(14), horario_fim=time(15))
        self.client.force_login(self.admin)

    def listar(self, **filtros):
        return [b.pk for b in self.client.get(reverse('bookings:booking_list'), filtros).context['bookings']]

    def test_filtros_por_data_sala_e_responsavel(self):
        self.assertEqual(self.listar(data='11/03/2027'), [self.b.pk])
        self.assertEqual(sorted(self.listar(sala=self.room.pk)), sorted([self.a.pk, self.c.pk]))
        self.assertEqual(self.listar(responsavel='Responsável B'), [self.b.pk])
        self.assertEqual(self.listar(sala=self.room.pk, data='12/03/2027'), [self.c.pk])

    def test_data_invalida_avisa_e_nao_filtra(self):
        response = self.client.get(reverse('bookings:booking_list'), {'data': '31/02/2027'})
        self.assertContains(response, 'Data inválida')
        self.assertEqual(len(response.context['bookings']), 3)

    def test_usuario_comum_nao_filtra_por_responsavel(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('bookings:booking_list'), {'responsavel': 'Responsável B'})
        self.assertNotContains(response, 'name="responsavel"')
        # Continua vendo só as próprias, mesmo forçando o parâmetro.
        self.assertEqual(sorted(b.pk for b in response.context['bookings']), sorted([self.a.pk, self.c.pk]))

    def test_paginacao_mantem_os_filtros(self):
        for semana in range(21):
            self.create_booking(sala=self.room2, usuario=self.admin2, data=date(2027, 4, 1) + timedelta(days=7 * semana))
        response = self.client.get(reverse('bookings:booking_list'), {'sala': self.room2.pk})
        self.assertContains(response, f'?sala={self.room2.pk}&amp;page=2')
