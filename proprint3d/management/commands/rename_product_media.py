import os
import re
import shutil
from django.core.management.base import BaseCommand
from proprint3d.models import (
    Product,
    ProductFile,
    ProductImage,
    _build_unique_product_path,
    _get_product_file_base_name,
)
from proprint3d.storage import PRIVATE_PREFIX, media_or_private_storage


class Command(BaseCommand):
    help = (
        "Renombra las imágenes y archivos 3D/adjuntos existentes de los productos del catálogo "
        "para que usen el slug del producto (con numeración simple en galería y archivos)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Muestra los cambios que se realizarían sin modificar archivos ni base de datos.',
        )

    def _already_matches(self, rel_path, folder, base_name, ext, numbered):
        clean_ext = (ext or '').lower()
        if numbered:
            pattern = rf"^{re.escape(folder)}/{re.escape(base_name)}-\d+{re.escape(clean_ext)}$"
            return bool(re.match(pattern, rel_path))
        expected = f"{folder}/{base_name}{clean_ext}"
        if rel_path == expected:
            return True
        pattern = rf"^{re.escape(folder)}/{re.escape(base_name)}-\d+{re.escape(clean_ext)}$"
        return bool(re.match(pattern, rel_path))

    def _rename_field(self, model_cls, obj, field_name, folder, base_name, storage, numbered, dry_run, extra_updates=None):
        field_file = getattr(obj, field_name)
        if not field_file or not field_file.name:
            return None, None

        norm_name = str(field_file.name).replace('\\', '/')
        is_private = storage is media_or_private_storage and norm_name.startswith(PRIVATE_PREFIX)
        prefix = PRIVATE_PREFIX if is_private else ''
        rel_name = norm_name[len(PRIVATE_PREFIX):] if is_private else norm_name

        _, ext = os.path.splitext(rel_name)
        if self._already_matches(rel_name, folder, base_name, ext, numbered=numbered):
            return None, None

        target_rel = _build_unique_product_path(folder, base_name, ext, storage, numbered=numbered)
        new_db_name = f"{prefix}{target_rel}"

        old_path = storage.path(norm_name)
        new_path = storage.path(new_db_name)

        if not os.path.exists(old_path):
            self.stdout.write(self.style.WARNING(f"  [omitido - no existe en disco] {norm_name}"))
            return None, None

        if old_path == new_path:
            return None, None

        if dry_run:
            self.stdout.write(f"  [dry-run] {norm_name} -> {new_db_name}")
            return norm_name, new_db_name

        os.makedirs(os.path.dirname(new_path), exist_ok=True)
        shutil.move(old_path, new_path)

        updates = {field_name: new_db_name}
        if extra_updates:
            updates.update(extra_updates(new_db_name))
        model_cls.objects.filter(pk=obj.pk).update(**updates)
        self.stdout.write(f"  {norm_name} -> {new_db_name}")
        return norm_name, new_db_name

    def handle(self, *args, **options):
        dry_run = bool(options.get('dry_run'))
        products = Product.objects.prefetch_related('images', 'files').order_by('id')

        renamed_main = 0
        renamed_gallery = 0
        renamed_model = 0
        renamed_files = 0

        model_storage = Product._meta.get_field('model_file').storage
        pfile_storage = ProductFile._meta.get_field('file').storage

        for product in products:
            base_name = _get_product_file_base_name(product)

            # 1. Imagen principal
            old_m, new_m = self._rename_field(
                Product, product, 'main_image', 'products', base_name,
                media_or_private_storage, numbered=False, dry_run=dry_run
            )
            if new_m:
                renamed_main += 1

            # 2. Galería de imágenes
            for img in product.images.order_by('id'):
                _, new_g = self._rename_field(
                    ProductImage, img, 'image', 'products/gallery', base_name,
                    media_or_private_storage, numbered=True, dry_run=dry_run
                )
                if new_g:
                    renamed_gallery += 1

            # 3. Archivo 3D legado (Product.model_file)
            old_mf, new_mf = self._rename_field(
                Product, product, 'model_file', 'models_3d', base_name,
                model_storage, numbered=False, dry_run=dry_run
            )
            if new_mf:
                renamed_model += 1

            # 4. Archivos adjuntos (ProductFile)
            for pf in product.files.order_by('id'):
                pf_norm = str(pf.file.name).replace('\\', '/') if (pf.file and pf.file.name) else ''
                # Si apuntaba al mismo archivo legado recién renombrado, sincronizar referencia
                if old_mf and new_mf and pf_norm == old_mf:
                    if dry_run:
                        self.stdout.write(f"  [dry-run] ProductFile #{pf.pk}: {pf_norm} -> {new_mf}")
                    else:
                        ProductFile.objects.filter(pk=pf.pk).update(
                            file=new_mf,
                            original_name=os.path.basename(new_mf),
                        )
                        self.stdout.write(f"  ProductFile #{pf.pk}: {pf_norm} -> {new_mf}")
                    renamed_files += 1
                    continue

                _, new_pf = self._rename_field(
                    ProductFile, pf, 'file', 'models_3d', base_name,
                    pfile_storage, numbered=True, dry_run=dry_run,
                    extra_updates=lambda new_name: {'original_name': os.path.basename(new_name)},
                )
                if new_pf:
                    renamed_files += 1

        mode_label = "DRY-RUN completado" if dry_run else "Renombrado completado"
        self.stdout.write(self.style.SUCCESS(
            f"{mode_label}: {renamed_main} imagen(es) principal(es), "
            f"{renamed_gallery} imagen(es) de galería, "
            f"{renamed_model} modelo(s) 3D legado(s), "
            f"{renamed_files} archivo(s) adjunto(s)."
        ))
