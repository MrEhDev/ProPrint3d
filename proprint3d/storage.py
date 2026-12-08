import os
import shutil
from pathlib import Path
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

PRIVATE_PREFIX = 'private/'


@deconstructible
class MediaOrPrivateStorage(FileSystemStorage):
    """
    Almacenamiento dual para archivos de producto:
    - Rutas con prefijo 'private/' se guardan en PRIVATE_MEDIA_ROOT y se sirven por /private-media/.
    - El resto se guarda en MEDIA_ROOT y se sirve por MEDIA_URL.
    """

    def _is_private(self, name):
        return bool(name and str(name).replace('\\', '/').startswith(PRIVATE_PREFIX))

    def _strip_private_prefix(self, name):
        normalized = str(name).replace('\\', '/')
        if normalized.startswith(PRIVATE_PREFIX):
            return normalized[len(PRIVATE_PREFIX):]
        return normalized

    @property
    def private_location(self):
        return str(getattr(settings, 'PRIVATE_MEDIA_ROOT', Path(settings.BASE_DIR) / 'private_media'))

    @property
    def private_base_url(self):
        url = str(getattr(settings, 'PRIVATE_MEDIA_URL', '/private-media/'))
        if not url.startswith('/'):
            url = '/' + url
        if not url.endswith('/'):
            url += '/'
        return url

    def path(self, name):
        if self._is_private(name):
            rel = self._strip_private_prefix(name)
            return os.path.normpath(os.path.join(self.private_location, rel))
        return super().path(name)

    def url(self, name):
        if self._is_private(name):
            rel = self._strip_private_prefix(name)
            return self.private_base_url + rel.lstrip('/')
        return super().url(name)

    def _save(self, name, content):
        if self._is_private(name):
            rel = self._strip_private_prefix(name)
            full_path = self.path(name)
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            if os.path.exists(full_path):
                dir_name, file_name = os.path.split(rel)
                file_root, file_ext = os.path.splitext(file_name)
                counter = 1
                while True:
                    candidate_rel = os.path.join(dir_name, f"{file_root}_{counter}{file_ext}").replace('\\', '/')
                    candidate_name = f"{PRIVATE_PREFIX}{candidate_rel}"
                    if not os.path.exists(self.path(candidate_name)):
                        name = candidate_name
                        full_path = self.path(name)
                        break
                    counter += 1
            with open(full_path, 'wb') as dest:
                for chunk in content.chunks():
                    dest.write(chunk)
            return name
        return super()._save(name, content)

    def exists(self, name):
        if self._is_private(name):
            return os.path.lexists(self.path(name))
        return super().exists(name)

    def delete(self, name):
        if self._is_private(name):
            full_path = self.path(name)
            if os.path.lexists(full_path):
                os.remove(full_path)
            return
        return super().delete(name)

    def size(self, name):
        if self._is_private(name):
            return os.path.getsize(self.path(name))
        return super().size(name)


media_or_private_storage = MediaOrPrivateStorage()


def move_stored_file_privacy(file_field, make_private):
    """
    Mueve un archivo en disco entre MEDIA_ROOT y PRIVATE_MEDIA_ROOT según make_private.
    Devuelve el nuevo nombre si cambió, o None si no hubo cambio.
    """
    if not file_field or not file_field.name:
        return None

    current_name = str(file_field.name).replace('\\', '/')
    is_currently_private = current_name.startswith(PRIVATE_PREFIX)
    if is_currently_private == bool(make_private):
        return None

    if make_private:
        new_name = f"{PRIVATE_PREFIX}{current_name.lstrip('/')}"
    else:
        new_name = current_name[len(PRIVATE_PREFIX):]

    storage = media_or_private_storage
    old_path = storage.path(current_name)
    new_path = storage.path(new_name)

    if os.path.exists(old_path):
        os.makedirs(os.path.dirname(new_path), exist_ok=True)
        shutil.move(old_path, new_path)

    return new_name
