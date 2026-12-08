import datetime
import json
import os
from django.conf import settings


SCOPES = ['https://www.googleapis.com/auth/calendar']


def _load_service_account_credentials():
    """Carga las credenciales de la Service Account desde env var o archivo JSON local."""
    from google.oauth2 import service_account

    raw_json = os.environ.get('GOOGLE_CALENDAR_SA_JSON', '').strip()
    if raw_json:
        info = json.loads(raw_json)
        return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)

    candidate_paths = [
        os.environ.get('GOOGLE_CALENDAR_SA_FILE', '').strip(),
        os.path.join(settings.BASE_DIR, 'proprint3d-.json'),
        os.path.join(settings.BASE_DIR, 'credentials', 'google_calendar_sa.json'),
    ]
    for path in candidate_paths:
        if path and os.path.isfile(path):
            return service_account.Credentials.from_service_account_file(path, scopes=SCOPES)
    return None


def _get_branch_timezone(branch):
    if branch and getattr(branch, 'slug', '') == 'canarias':
        return 'Atlantic/Canary'
    return 'Europe/Madrid'


DEFAULT_BRANCH_CALENDAR_IDS = {
    'espana': '37e3ee0c5ed6a300b5677a8ca95b2c6e8f3470ae7bfa6f7ecbbb6aac339c6811@group.calendar.google.com',
    'canarias': 'b42cff7e2d2caf24dcc6ef036b02f44184364a21ae39aa4d62195cd273092c35@group.calendar.google.com',
}


def sync_order_hand_delivery_event(order):
    """
    Crea, actualiza o elimina el evento de entrega en mano en el Google Calendar
    de la sede del pedido.
    Devuelve dict: {'synced': bool, 'action': str, 'event_id': str, 'html_link': str, 'error': str}
    """
    from proprint3d.models import Branch
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    branch = order.branch or Branch.objects.filter(is_main=True).first()
    branch_slug = (branch.slug if branch else 'espana').strip().lower()
    calendar_id = ((branch.google_calendar_id if branch else '') or DEFAULT_BRANCH_CALENDAR_IDS.get(branch_slug, '')).strip()
    if not calendar_id:
        return {'synced': False, 'action': 'no_calendar_id', 'event_id': order.google_calendar_event_id or '', 'html_link': '', 'error': 'La sede no tiene Google Calendar ID configurado.'}

    creds = _load_service_account_credentials()
    if not creds:
        return {'synced': False, 'action': 'no_credentials', 'event_id': order.google_calendar_event_id or '', 'html_link': '', 'error': 'Credenciales de Google Calendar no encontradas.'}

    service = build('calendar', 'v3', credentials=creds, cache_discovery=False)

    should_have_event = (
        bool(order.hand_delivery_datetime)
        and (order.shipping or '').strip().lower() == 'en mano'
        and order.status != 'Cancelado'
    )

    if not should_have_event:
        if order.google_calendar_event_id:
            try:
                service.events().delete(calendarId=calendar_id, eventId=order.google_calendar_event_id).execute()
            except HttpError as e:
                if e.resp.status not in (404, 410):
                    return {'synced': False, 'action': 'delete_error', 'event_id': order.google_calendar_event_id, 'html_link': '', 'error': str(e)}
            order.google_calendar_event_id = ''
            order.save(update_fields=['google_calendar_event_id'])
            return {'synced': True, 'action': 'deleted', 'event_id': '', 'html_link': '', 'error': ''}
        return {'synced': True, 'action': 'skipped', 'event_id': '', 'html_link': '', 'error': ''}

    tz_name = _get_branch_timezone(branch)
    dt = order.hand_delivery_datetime
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    end_dt = dt + datetime.timedelta(minutes=30)

    items = list(order.items.select_related('product').all())
    if items:
        pieces_lines = [
            f"- {it.quantity}x {it.product.title if it.product else it.description}"
            for it in items
        ]
    else:
        pieces_lines = [f"- {order.quantity}x {order.description or 'Pieza personalizada'}"]

    desc_parts = [
        f"Pedido #{order.id} · {order.client_name}",
    ]
    if order.whatsapp_phone:
        desc_parts.append(f"WhatsApp/Tel: +{order.whatsapp_phone}")
    elif order.client_phone or order.client_contact:
        desc_parts.append(f"Contacto: {order.client_phone or order.client_contact}")
    if order.price is not None:
        rem = float(order.remaining_amount or 0)
        if order.deposit_amount and rem > 0:
            desc_parts.append(f"Total: €{float(order.price):.2f} (Resta por cobrar: €{rem:.2f})")
        else:
            desc_parts.append(f"Total: €{float(order.price):.2f}")
    desc_parts.append("")
    desc_parts.append("Piezas:")
    desc_parts.extend(pieces_lines)
    if order.notes:
        desc_parts.append("")
        desc_parts.append(f"Notas: {order.notes}")

    event_body = {
        'summary': f"🤝 Entrega 3D #{order.id} · {order.client_name}",
        'location': branch.display_location if branch else '',
        'description': "\n".join(desc_parts),
        'start': {
            'dateTime': dt.strftime('%Y-%m-%dT%H:%M:%S'),
            'timeZone': tz_name,
        },
        'end': {
            'dateTime': end_dt.strftime('%Y-%m-%dT%H:%M:%S'),
            'timeZone': tz_name,
        },
    }

    try:
        if order.google_calendar_event_id:
            try:
                updated = service.events().update(
                    calendarId=calendar_id,
                    eventId=order.google_calendar_event_id,
                    body=event_body,
                ).execute()
                return {
                    'synced': True,
                    'action': 'updated',
                    'event_id': updated.get('id', order.google_calendar_event_id),
                    'html_link': updated.get('htmlLink', ''),
                    'error': '',
                }
            except HttpError as e:
                if e.resp.status not in (404, 410):
                    raise

        created = service.events().insert(calendarId=calendar_id, body=event_body).execute()
        event_id = created.get('id', '')
        if event_id != order.google_calendar_event_id:
            order.google_calendar_event_id = event_id
            order.save(update_fields=['google_calendar_event_id'])
        return {
            'synced': True,
            'action': 'created',
            'event_id': event_id,
            'html_link': created.get('htmlLink', ''),
            'error': '',
        }
    except Exception as e:
        return {
            'synced': False,
            'action': 'error',
            'event_id': order.google_calendar_event_id or '',
            'html_link': '',
            'error': str(e),
        }
