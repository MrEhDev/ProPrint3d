from django.apps import AppConfig
from django.conf import settings
import os


def _configure_sqlite_pragma(sender, connection, **kwargs):
    """Activa WAL mode y busy_timeout en SQLite para reducir bloqueos concurrentes."""
    if connection.vendor == 'sqlite':
        try:
            with connection.cursor() as cursor:
                cursor.execute('PRAGMA journal_mode=WAL;')
                cursor.execute('PRAGMA synchronous=NORMAL;')
                cursor.execute('PRAGMA busy_timeout=5000;')
        except Exception:
            pass


class Proprint3DConfig(AppConfig):
    name = 'proprint3d'

    def ready(self):
        """Configura SQLite WAL y crea index.html de redirección en carpetas de media."""
        from django.db.backends.signals import connection_created
        connection_created.connect(_configure_sqlite_pragma, dispatch_uid='proprint3d_sqlite_wal')

        redirect_html = '<!DOCTYPE html><html><head><meta http-equiv="refresh" content="0; url=/"><meta name="robots" content="noindex, follow"></head><body><script>window.location.replace("/");</script></body></html>'
        media_root = getattr(settings, 'MEDIA_ROOT', None)
        if media_root and os.path.exists(media_root):
            try:
                for target_dir in [str(media_root), os.path.join(str(media_root), 'products')]:
                    if os.path.exists(target_dir):
                        idx_file = os.path.join(target_dir, 'index.html')
                        if not os.path.exists(idx_file):
                            with open(idx_file, 'w', encoding='utf-8') as f:
                                f.write(redirect_html)
            except Exception:
                pass

