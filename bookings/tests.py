"""Aceitação CA-04 a CA-10, privacidade e concorrência com PostgreSQL real.

TransactionTestCase abre transações independentes em conexões distintas: não
substitui o teste concorrente por mocks ou por SQLite.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, OperationalError, close_old_connections, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from rooms.models import Equipamento, Sala
from .models import EventoReserva, Reserva
from .services import approve_request, cancel_booking, reject_request, request_booking, save_booking, withdraw_request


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

    def post_data(self, **overrides):
        result = {'sala': self.room.pk, 'usuario': self.user.pk, 'data': self.day.isoformat(), 'horario_inicio': '10:00', 'horario_fim': '11:00'}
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
        response = self.client.post(reverse('bookings:booking_create'), self.post_data(usuario=self.other.pk, horario_inicio='10:30', horario_fim='11:30'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertEqual(Reserva.objects.count(), 1)

    def test_ca06_user_conflict_returns_form_and_no_extra_booking(self):
        self.create_booking()
        self.client.force_login(self.admin)
        response = self.client.post(reverse('bookings:booking_create'), self.post_data(sala=self.room2.pk, horario_inicio='10:30', horario_fim='11:30'))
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
        response = self.client.get(reverse('rooms:availability'), {'data': self.day.isoformat(), 'horario_inicio': '10:00', 'horario_fim': '11:00', 'sala': self.room.pk})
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
        data = self.post_data(data='2027-03-09', horario_inicio='12:00', horario_fim='13:00')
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

