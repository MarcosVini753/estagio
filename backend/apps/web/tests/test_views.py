from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.access.tests.helpers import login_test_account
from apps.computers.models import Computer
from apps.configuration.models import (
    BookingPolicy,
    CalendarException,
    OperatingSchedule,
    RoomNotice,
    Weekday,
)
from apps.configuration.tests.factories import create_operating_schedule
from apps.core.enums import DemoProfile
from apps.occurrences.models import Occurrence
from apps.operations.models import Reservation, UseSession
from apps.operations.tests.factories import create_reservation


class RoomUserWebTest(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.tomorrow = self.today + timedelta(days=1)
        self.fixed_now = self.aware(self.today, time(8))
        self.computer = Computer.objects.create(
            code="PC-01",
            description="Computador 01",
            notes="Próximo à entrada",
        )
        self.other_computer = Computer.objects.create(
            code="PC-02",
            description="Computador 02",
        )
        OperatingSchedule.objects.all().delete()
        create_operating_schedule(
            valid_from=self.today - timedelta(days=1),
            weekday_windows={
                weekday: [(time(7), time(22))] for weekday in Weekday.values
            },
        )
        BookingPolicy.objects.create(
            max_future_reservations_per_user=3,
            valid_from=self.today - timedelta(days=1),
        )

    def aware(self, target_date, target_time):
        return timezone.make_aware(
            datetime.combine(target_date, target_time),
            timezone.get_current_timezone(),
        )

    def login_room_user(self):
        return login_test_account(
            self.client,
            DemoProfile.ROOM_USER,
            user_reference="aluno-si-001",
        )

    def test_login_page_does_not_disclose_roles_or_accept_profile_selection(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "CPF ou matrícula")
        self.assertContains(response, "Senha")
        self.assertNotContains(response, "Ambiente de demonstração")
        self.assertNotContains(response, "Use apenas dados fictícios")
        self.assertNotContains(response, "Administrador do Sistema")
        invalid = self.client.post("/", {"profile": "SYSTEM_ADMIN"})
        self.assertEqual(invalid.status_code, 200)
        self.assertFalse(self.client.session.get("demo_profile"))

    def test_html_login_uses_identifier_and_logout_clears_session(self):
        account = self.login_room_user()
        identifier = account.identifiers.get().normalized_value
        self.client.logout()

        response = self.client.post(
            "/",
            {"username": identifier, "password": "TestPassword123!"},
        )

        self.assertRedirects(
            response, "/sala/computadores/", fetch_redirect_response=False
        )
        self.assertFalse(self.client.session.get("demo_profile"))
        self.assertEqual(self.client.cookies["sessionid"]["expires"], "")
        self.assertEqual(
            self.client.get("/sala/computadores/").status_code,
            200,
        )
        logged_out = self.client.post("/sair/")
        self.assertRedirects(logged_out, "/", fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get("/sala/computadores/"),
            "/",
            fetch_redirect_response=False,
        )

    def test_active_notice_is_visible_before_and_after_login(self):
        RoomNotice.objects.create(
            notice_type=RoomNotice.NoticeType.SPECIAL_HOURS,
            title="Horário especial hoje",
            message="A sala encerrará mais cedo.",
            effective_from=self.today,
            effective_until=self.today,
            visible_from=timezone.now() - timedelta(hours=1),
            created_by_profile="LIBRARY_SUPERVISOR",
        )

        home = self.client.get("/")
        self.login_room_user()
        computers = self.client.get("/sala/computadores/")

        self.assertContains(home, "Horário especial hoje")
        self.assertContains(computers, "Horário especial hoje")

    def test_monitor_reaches_its_functional_area(self):
        login_test_account(self.client, DemoProfile.ROOM_MONITOR)
        response = self.client.get("/")
        self.assertRedirects(response, "/monitor/")

    def test_admin_cannot_be_provisioned_as_an_access_account(self):
        from apps.access.services import create_access_account

        with self.assertRaises(ValueError):
            create_access_account(
                profile=DemoProfile.SYSTEM_ADMIN,
                display_name="Administrador",
                password="TestPassword123!",
                identifiers=[("MATRICULA", "admin-test")],
            )

    def test_room_user_pages_require_compatible_profile(self):
        response = self.client.get("/sala/computadores/")

        self.assertRedirects(response, "/")

        self.login_room_user()
        login_test_account(self.client, DemoProfile.ROOM_MONITOR)
        changed_profile = self.client.get("/sala/computadores/")
        self.assertRedirects(changed_profile, "/", fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/"), "/monitor/")

    def test_computers_render_today_tomorrow_search_and_htmx_partial(self):
        self.login_room_user()
        with patch(
            "apps.operations.availability.timezone.now",
            return_value=self.fixed_now,
        ):
            today_response = self.client.get("/sala/computadores/?day=today")
            tomorrow_response = self.client.get(
                "/sala/computadores/?day=tomorrow&q=PC-02"
            )
            partial = self.client.get(
                "/sala/computadores/?day=tomorrow",
                HTTP_HX_REQUEST="true",
                HTTP_HX_TARGET="screen-content",
            )
            detail = self.client.get(
                f"/sala/computadores/{self.computer.pk}/",
                {
                    "day": "tomorrow",
                    "starts_at": self.aware(self.tomorrow, time(9)).isoformat(),
                },
                HTTP_HX_REQUEST="true",
            )

        self.assertContains(today_response, "Computador 01")
        self.assertContains(today_response, "Hoje")
        self.assertContains(today_response, "Usuário da Sala")
        self.assertContains(today_response, 'id="search-day-input"', count=1)
        self.assertNotContains(today_response, "Perfil de teste")
        self.assertNotContains(today_response, "Ambiente de demonstração")
        self.assertNotContains(tomorrow_response, "Computador 01")
        self.assertContains(tomorrow_response, "Computador 02")
        self.assertContains(tomorrow_response, "horários disponíveis")
        self.assertContains(partial, 'id="screen-content"')
        self.assertContains(partial, 'hx-swap-oob="outerHTML"')
        self.assertNotContains(partial, "<!doctype html>")
        self.assertContains(detail, "15 min")
        self.assertContains(detail, "30 min")

    def test_room_user_screen_hides_operational_tolerances_and_uses_planned_end(self):
        self.login_room_user()
        reservation = create_reservation(
            user_reference="aluno-si-001",
            computer=self.computer,
            starts_at=self.aware(self.tomorrow, time(9)),
            ends_at=self.aware(self.tomorrow, time(10)),
            created_by_profile="ROOM_USER",
        )

        agenda = self.client.get("/sala/agenda/")
        with patch(
            "apps.operations.availability.timezone.now",
            return_value=self.fixed_now,
        ):
            detail = self.client.get(
                f"/sala/computadores/{self.computer.pk}/?day=today",
                HTTP_HX_REQUEST="true",
            )

        self.assertContains(agenda, "09:00–10:00")
        self.assertNotContains(
            agenda, reservation.check_in_deadline_at.strftime("%H:%M")
        )
        self.assertNotContains(agenda, reservation.exit_deadline_at.strftime("%H:%M"))
        self.assertContains(detail, 'name="planned_ends_at"')
        self.assertNotContains(detail, 'name="slot_count"')

    def test_agenda_and_problems_paginate_without_losing_search(self):
        self.login_room_user()
        reservations = []
        for index in range(26):
            starts_at = self.fixed_now - timedelta(days=index + 1)
            reservations.append(
                create_reservation(
                    user_reference="aluno-si-001",
                    computer=self.computer,
                    starts_at=starts_at,
                    ends_at=starts_at + timedelta(minutes=15),
                    status=Reservation.Status.CANCELLED,
                    cancelled_by_profile="ROOM_USER",
                    cancelled_at=starts_at - timedelta(hours=1),
                    cancellation_reason=f"Cancelamento pesquisável {index}",
                    created_by_profile="ROOM_USER",
                )
            )
            Occurrence.objects.create(
                reported_by_reference="aluno-si-001",
                computer=self.computer,
                description=f"Problema paginado {index}",
            )

        agenda = self.client.get("/sala/agenda/?page=2")
        agenda_search = self.client.get("/sala/agenda/?q=pesquisável+0")
        problems = self.client.get("/sala/problemas/?page=2")

        self.assertContains(agenda, 'aria-label="Paginação"')
        self.assertContains(agenda, "Página 2 de 2")
        self.assertContains(agenda, reservations[-1].computer.description)
        self.assertContains(agenda_search, "Cancelamento pesquisável 0")
        self.assertNotContains(agenda_search, "Cancelamento pesquisável 1")
        self.assertContains(problems, 'aria-label="Paginação"')
        self.assertContains(problems, "Página 2 de 2")

    def test_computers_present_closed_room(self):
        self.login_room_user()
        OperatingSchedule.objects.all().delete()
        create_operating_schedule(
            valid_from=self.today - timedelta(days=1),
            weekday_windows={(self.today.weekday() + 1) % 7: [(time(7), time(22))]},
        )

        with patch(
            "apps.operations.availability.timezone.now",
            return_value=self.fixed_now,
        ):
            response = self.client.get("/sala/computadores/?day=today")

        self.assertContains(response, "Sala fechada")
        self.assertContains(response, "Sem funcionamento nesta data")

    def test_creates_reservations_for_today_and_tomorrow(self):
        self.login_room_user()
        today_start = self.aware(self.today, time(9))
        tomorrow_start = self.aware(self.tomorrow, time(9))

        with patch(
            "apps.operations.services.reservations.timezone.now",
            return_value=self.fixed_now,
        ):
            today_response = self.client.post(
                "/sala/reservas/",
                {
                    "computer_id": self.computer.pk,
                    "day": "today",
                    "starts_at": today_start.isoformat(),
                    "slot_count": 2,
                },
            )
        tomorrow_response = self.client.post(
            "/sala/reservas/",
            {
                "computer_id": self.other_computer.pk,
                "day": "tomorrow",
                "starts_at": tomorrow_start.isoformat(),
                "slot_count": 3,
            },
        )

        self.assertRedirects(today_response, "/sala/agenda/")
        self.assertRedirects(tomorrow_response, "/sala/agenda/")
        self.assertEqual(Reservation.objects.count(), 2)
        self.assertEqual(
            Reservation.objects.get(computer=self.other_computer).ends_at,
            tomorrow_start + timedelta(minutes=45),
        )

    def test_booking_conflict_returns_refreshed_modal_without_persisting(self):
        self.login_room_user()
        starts_at = self.aware(self.tomorrow, time(9))
        create_reservation(
            user_reference="outro-usuario",
            computer=self.computer,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(minutes=30),
            created_by_profile="ROOM_USER",
        )

        response = self.client.post(
            "/sala/reservas/",
            {
                "computer_id": self.computer.pk,
                "day": "tomorrow",
                "starts_at": starts_at.isoformat(),
                "slot_count": 2,
            },
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="app-dialog-content",
        )

        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "conflita", status_code=409)
        self.assertContains(response, "Reservar horário", status_code=409)
        self.assertEqual(Reservation.objects.count(), 1)

    def test_agenda_lists_and_cancels_owned_booking(self):
        self.login_room_user()
        reservation = create_reservation(
            user_reference="aluno-si-001",
            computer=self.computer,
            starts_at=self.aware(self.tomorrow, time(9)),
            ends_at=self.aware(self.tomorrow, time(10)),
            created_by_profile="ROOM_USER",
        )

        agenda = self.client.get("/sala/agenda/")
        cancel = self.client.post(f"/sala/reservas/{reservation.pk}/cancelar/")

        self.assertContains(agenda, "Confirmada")
        self.assertContains(agenda, "09:00–10:00")
        self.assertRedirects(cancel, "/sala/agenda/")
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.CANCELLED)

    def test_agenda_refreshes_entry_action_when_check_in_window_opens(self):
        self.login_room_user()
        create_reservation(
            user_reference="aluno-si-001",
            computer=self.computer,
            starts_at=self.aware(self.today, time(9)),
            ends_at=self.aware(self.today, time(10)),
            created_by_profile="ROOM_USER",
        )

        with patch(
            "apps.web.views.timezone.now",
            return_value=self.aware(self.today, time(8, 56, 59)),
        ):
            before_window = self.client.get("/sala/agenda/")

        self.assertNotContains(before_window, "Registrar entrada")
        self.assertContains(before_window, 'hx-trigger="every 15s, refreshAgenda"')
        self.assertContains(before_window, 'hx-target="#agenda-content"')

        with patch(
            "apps.web.views.timezone.now",
            return_value=self.aware(self.today, time(8, 57)),
        ):
            refreshed = self.client.get(
                "/sala/agenda/",
                HTTP_HX_REQUEST="true",
                HTTP_HX_TARGET="agenda-content",
            )

        self.assertContains(refreshed, 'id="agenda-content"', count=1)
        self.assertNotContains(refreshed, "<!doctype html>")
        self.assertNotContains(refreshed, "08:57")
        self.assertNotContains(refreshed, "09:03")
        self.assertContains(refreshed, "Registrar entrada")

    def test_immediate_session_switch_and_finish_flow(self):
        self.login_room_user()
        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now,
        ):
            start = self.client.post(
                "/sala/sessao/iniciar/",
                {
                    "computer_id": self.computer.pk,
                    "planned_ends_at": self.aware(self.today, time(9)).isoformat(),
                    "user_reference": "identidade-injetada",
                    "affiliation_type": "PROFESSOR",
                    "institutional_unit": "Unidade injetada",
                },
            )
        active_session = UseSession.objects.get()

        with patch(
            "apps.operations.availability.timezone.now",
            return_value=self.fixed_now + timedelta(minutes=1),
        ):
            computers_page = self.client.get("/sala/computadores/?day=today")

        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now + timedelta(minutes=10),
        ):
            switch = self.client.post(
                f"/sala/sessao/{active_session.pk}/trocar/",
                {"computer_id": self.other_computer.pk},
            )
        with patch(
            "django.utils.timezone.now",
            return_value=self.fixed_now + timedelta(minutes=10),
        ):
            session_page = self.client.get("/sala/sessao/")

        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now + timedelta(minutes=20),
        ):
            finish = self.client.post(f"/sala/sessao/{active_session.pk}/encerrar/")

        self.assertRedirects(start, "/sala/sessao/")
        self.assertEqual(active_session.user_reference, "aluno-si-001")
        self.assertEqual(active_session.affiliation_type, "STUDENT")
        self.assertEqual(
            active_session.institutional_unit,
            "Sistemas de Informação",
        )
        self.assertContains(computers_page, "Ocupado")
        self.assertRedirects(switch, "/sala/sessao/")
        self.assertContains(session_page, "PC-01")
        self.assertContains(session_page, "PC-02")
        self.assertRedirects(finish, "/sala/computadores/")
        active_session.refresh_from_db()
        self.assertEqual(active_session.status, UseSession.Status.FINISHED)
        self.assertEqual(active_session.allocations.count(), 2)

    def test_switch_after_planned_end_hides_operational_tolerance(self):
        self.login_room_user()
        planned_end = self.aware(self.today, time(8, 30))
        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now,
        ):
            self.client.post(
                "/sala/sessao/iniciar/",
                {
                    "computer_id": self.computer.pk,
                    "planned_ends_at": planned_end.isoformat(),
                },
            )
        active_session = UseSession.objects.get()

        with (
            patch(
                "apps.operations.services.usage_sessions.timezone.now",
                return_value=planned_end,
            ),
            patch(
                "apps.operations.availability.timezone.now",
                return_value=planned_end,
            ),
        ):
            response = self.client.post(
                f"/sala/sessao/{active_session.pk}/trocar/",
                {"computer_id": self.other_computer.pk},
                HTTP_HX_REQUEST="true",
                HTTP_HX_TARGET="app-dialog-content",
            )

        self.assertEqual(response.status_code, 409)
        self.assertContains(
            response,
            "tempo planejado restante",
            status_code=409,
        )
        self.assertNotContains(response, "tolerância", status_code=409)
        self.assertNotContains(response, "08:33", status_code=409)
        self.assertEqual(active_session.allocations.count(), 1)

    def test_confirmation_forms_keep_their_non_javascript_post_fallback(self):
        self.login_room_user()
        reservation = create_reservation(
            user_reference="aluno-si-001",
            computer=self.computer,
            starts_at=self.aware(self.tomorrow, time(9)),
            ends_at=self.aware(self.tomorrow, time(10)),
            created_by_profile="ROOM_USER",
        )

        agenda = self.client.get("/sala/agenda/")
        response = self.client.post(f"/sala/reservas/{reservation.pk}/cancelar/")

        self.assertContains(agenda, "data-confirm-form")
        self.assertContains(agenda, "data-confirm-dialog")
        self.assertRedirects(response, "/sala/agenda/")
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.CANCELLED)

        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now,
        ):
            self.client.post(
                "/sala/sessao/iniciar/",
                {
                    "computer_id": self.computer.pk,
                    "planned_ends_at": self.aware(
                        self.today,
                        time(9),
                    ).isoformat(),
                },
            )
        active_session = UseSession.objects.get(status=UseSession.Status.ACTIVE)
        with patch(
            "django.utils.timezone.now",
            return_value=self.fixed_now,
        ):
            session_page = self.client.get("/sala/sessao/")

        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now + timedelta(minutes=5),
        ):
            finish_response = self.client.post(
                f"/sala/sessao/{active_session.pk}/encerrar/"
            )

        self.assertContains(session_page, "data-confirm-form")
        self.assertContains(session_page, "data-confirm-dialog")
        self.assertRedirects(finish_response, "/sala/computadores/")
        active_session.refresh_from_db()
        self.assertEqual(active_session.status, UseSession.Status.FINISHED)

    def test_concurrent_immediate_start_refreshes_modal_with_error(self):
        self.login_room_user()
        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now,
        ):
            self.client.post(
                "/sala/sessao/iniciar/",
                {
                    "computer_id": self.computer.pk,
                    "planned_ends_at": self.aware(self.today, time(9)).isoformat(),
                },
            )
        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now + timedelta(minutes=1),
        ):
            response = self.client.post(
                "/sala/sessao/iniciar/",
                {
                    "computer_id": self.other_computer.pk,
                    "planned_ends_at": self.aware(self.today, time(8, 30)).isoformat(),
                },
                HTTP_HX_REQUEST="true",
                HTTP_HX_TARGET="app-dialog-content",
            )

        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "já possui uma sessão ativa", status_code=409)
        self.assertContains(response, "Trocar para este computador", status_code=409)
        self.assertEqual(UseSession.objects.count(), 1)

    def test_mutation_routes_reject_get(self):
        self.login_room_user()

        response = self.client.get("/sala/sessao/iniciar/")

        self.assertEqual(response.status_code, 405)

    def test_invalid_immediate_start_stays_in_accessible_modal(self):
        self.login_room_user()

        response = self.client.post(
            "/sala/sessao/iniciar/",
            {"computer_id": self.computer.pk, "planned_ends_at": ""},
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="app-dialog-content",
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'role="alert"', status_code=400)
        self.assertEqual(UseSession.objects.count(), 0)

    def test_booking_check_in_starts_session(self):
        self.login_room_user()
        reservation = create_reservation(
            user_reference="aluno-si-001",
            affiliation_type="STUDENT",
            institutional_unit="Sistemas de Informação",
            computer=self.computer,
            starts_at=self.aware(self.today, time(9)),
            ends_at=self.aware(self.today, time(10)),
            created_by_profile="ROOM_USER",
        )

        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.aware(self.today, time(8, 57)),
        ):
            response = self.client.post(f"/sala/reservas/{reservation.pk}/entrada/")

        self.assertRedirects(response, "/sala/sessao/")
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.USED)
        session = UseSession.objects.get()
        self.assertEqual(session.reservation, reservation)
        self.assertEqual(session.started_at, self.aware(self.today, time(8, 57)))

    def test_problem_is_linked_to_matching_active_allocation(self):
        self.login_room_user()
        with patch(
            "apps.operations.services.usage_sessions.timezone.now",
            return_value=self.fixed_now,
        ):
            self.client.post(
                "/sala/sessao/iniciar/",
                {
                    "computer_id": self.computer.pk,
                    "planned_ends_at": self.aware(self.today, time(9)).isoformat(),
                },
            )
        active_session = UseSession.objects.get()
        allocation = active_session.allocations.get()

        with patch(
            "django.utils.timezone.now",
            return_value=self.fixed_now,
        ):
            response = self.client.post(
                "/sala/problemas/",
                {
                    "computer_id": self.computer.pk,
                    "description": "O mouse não está funcionando.",
                },
            )

        self.assertRedirects(response, "/sala/problemas/")
        occurrence = active_session.occurrences.get()
        self.assertEqual(occurrence.computer, self.computer)
        self.assertEqual(occurrence.allocation, allocation)

        Occurrence.objects.create(
            reported_by_reference="outro-usuario",
            computer=self.other_computer,
            description="Ocorrência de outra pessoa.",
        )
        own_problems = self.client.get("/sala/problemas/")
        self.assertContains(own_problems, "O mouse não está funcionando.")
        self.assertNotContains(own_problems, "Ocorrência de outra pessoa.")

    def test_search_preserves_selected_day_parameter_via_oob_swap(self):
        self.login_room_user()
        with patch("django.utils.timezone.now", return_value=self.fixed_now):
            tomorrow_screen = self.client.get(
                "/sala/computadores/?day=tomorrow",
                HTTP_HX_REQUEST="true",
                HTTP_HX_TARGET="screen-content",
            )
        self.assertContains(tomorrow_screen, 'name="day" value="tomorrow"')
        self.assertContains(tomorrow_screen, 'hx-swap-oob="outerHTML"')

        with patch("django.utils.timezone.now", return_value=self.fixed_now):
            search_tomorrow = self.client.get(
                f"/sala/computadores/?day=tomorrow&q={self.computer.code}"
            )
        self.assertContains(search_tomorrow, self.computer.code)
        self.assertContains(search_tomorrow, 'name="day" value="tomorrow"')

    def test_room_status_presentation_handles_special_hours_and_after_closing(self):
        self.login_room_user()
        CalendarException.objects.create(
            date=self.today,
            exception_type=CalendarException.ExceptionType.SPECIAL_HOURS,
            opens_at=time(8),
            closes_at=time(12),
            description="Horário especial de teste.",
        )

        with patch(
            "django.utils.timezone.now",
            return_value=self.aware(self.today, time(9)),
        ):
            open_special = self.client.get("/sala/computadores/?day=today")

        self.assertContains(open_special, "Sala aberta (horário especial)")
        self.assertContains(open_special, "08:00–12:00")
        self.assertNotContains(open_special, "Sala fechada")

        with patch(
            "django.utils.timezone.now",
            return_value=self.aware(self.today, time(21, 30)),
        ):
            after_hours = self.client.get("/sala/computadores/?day=today")

        self.assertContains(after_hours, "Sala fechada")
        self.assertNotContains(after_hours, "Sala aberta")

    def test_agenda_disables_cancellation_when_within_cancellation_limit_minutes(
        self,
    ):
        self.login_room_user()
        policy = BookingPolicy.objects.order_by("-valid_from").first()
        if policy:
            policy.cancellation_limit_minutes = 30
            policy.save(update_fields=["cancellation_limit_minutes", "updated_at"])
        else:
            policy = BookingPolicy.objects.create(
                cancellation_limit_minutes=30,
                valid_from=self.today - timedelta(days=1),
            )
        reservation = create_reservation(
            user_reference="aluno-si-001",
            computer=self.computer,
            starts_at=self.aware(self.tomorrow, time(9)),
            ends_at=self.aware(self.tomorrow, time(10)),
            booking_policy=policy,
            created_by_profile="ROOM_USER",
        )

        with patch(
            "django.utils.timezone.now",
            return_value=self.aware(self.tomorrow, time(8, 45)),
        ):
            agenda = self.client.get("/sala/agenda/")
            response = self.client.post(f"/sala/reservas/{reservation.pk}/cancelar/")

        self.assertNotContains(
            agenda,
            f'action="/sala/reservas/{reservation.pk}/cancelar/"',
        )
        self.assertContains(agenda, "Prazo de cancelamento encerrado às 08:30")
        self.assertEqual(response.status_code, 409)
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.CONFIRMED)
