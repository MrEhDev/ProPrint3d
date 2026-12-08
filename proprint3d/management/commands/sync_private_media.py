import os
import shutil
from django.conf import settings
from django.core.management.base import BaseCommand
from proprint3d.models import Category, Product, ProductImage
from proprint3d.storage import PRIVATE_PREFIX, media_or_private_storage


class Command(BaseCommand):
    help = (
        "Sincroniza y limpia en MEDIA_ROOT las imágenes de productos en categorías privadas, "
        "moviéndolas a PRIVATE_MEDIA_ROOT y eliminando cualquier copia residual en /media/."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--category',
            type=str,
            default='',
            help='Slug opcional de la categoría privada a limpiar (ej. gta-vi). Si se omite, procesa todas las privadas.',
        )

    def handle(self, *args, **options):
        cat_slug = (options.get('category') or '').strip()
        cats_qs = Category.objects.filter(is_private=True)
        if cat_slug:
            cats_qs = cats_qs.filter(slug=cat_slug)

        categories = list(cats_qs)
        if not categories:
            self.stdout.write(self.style.WARNING('No se encontraron categorías privadas con ese filtro.'))
            return

        products = Product.objects.filter(categories__in=categories).distinct().prefetch_related('images')
        moved_count = 0
        removed_residuals = 0
        public_urls_to_purge = []

        media_root = os.path.abspath(str(settings.MEDIA_ROOT))

        for product in products:
            product.sync_media_privacy()

            # Revisar main_image y galería por si quedó alguna copia residual en MEDIA_ROOT
            fields_to_check = []
            if product.main_image and product.main_image.name:
                fields_to_check.append(('main_image', product, product.main_image.name))
            for img in product.images.all():
                if img.image and img.image.name:
                    fields_to_check.append(('gallery', img, img.image.name))

            for kind, obj, name in fields_to_check:
                normalized = str(name).replace('\\', '/')
                rel_public = normalized[len(PRIVATE_PREFIX):] if normalized.startswith(PRIVATE_PREFIX) else normalized.lstrip('/')
                public_path = os.path.abspath(os.path.join(media_root, rel_public))
                private_name = f"{PRIVATE_PREFIX}{rel_public}"
                private_path = media_or_private_storage.path(private_name)

                public_urls_to_purge.append(f"/media/{rel_public}")

                if os.path.exists(public_path):
                    if not os.path.exists(private_path):
                        os.makedirs(os.path.dirname(private_path), exist_ok=True)
                        shutil.move(public_path, private_path)
                        moved_count += 1
                    else:
                        os.remove(public_path)
                        removed_residuals += 1

                    if not normalized.startswith(PRIVATE_PREFIX):
                        if kind == 'main_image':
                            Product.objects.filter(pk=obj.pk).update(main_image=private_name)
                        else:
                            ProductImage.objects.filter(pk=obj.pk).update(image=private_name)

        self.stdout.write(self.style.SUCCESS(
            f"Proceso completado: {products.count()} producto(s) revisado(s), "
            f"{moved_count} archivo(s) movido(s), {removed_residuals} copia(s) residual(es) eliminada(s) de MEDIA_ROOT."
        ))
        if public_urls_to_purge:
            self.stdout.write("URLs antiguas a purgar en Cloudflare si siguen cacheadas:")
            for url in sorted(set(public_urls_to_purge)):
                self.stdout.write(f"  {url}")
