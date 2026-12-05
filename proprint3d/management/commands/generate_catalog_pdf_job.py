import json
import os
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from proprint3d.models import Branch
from proprint3d.utils.catalog_pdf import generate_catalog_pdf_to_cache


class Command(BaseCommand):
    help = "Genera en segundo plano un catálogo PDF y lo almacena en la caché persistente en disco."

    def add_arguments(self, parser):
        parser.add_argument(
            '--job-file',
            required=True,
            help="Ruta al archivo JSON con los parámetros de generación del catálogo.",
        )

    def handle(self, *args, **options):
        job_file = options['job_file']
        if not os.path.exists(job_file):
            raise CommandError(f"No existe el archivo de trabajo: {job_file}")

        with open(job_file, 'r', encoding='utf-8') as f:
            payload = json.load(f)

        media_root = payload.get('media_root')
        if media_root:
            settings.MEDIA_ROOT = media_root

        branch = None
        branch_slug = payload.get('branch_slug')
        if branch_slug:
            branch = Branch.objects.filter(slug=branch_slug, is_active=True).first()
        if not branch:
            branch = Branch.objects.filter(is_main=True, is_active=True).first()

        generate_catalog_pdf_to_cache(
            category_slug=payload.get('category_slug'),
            category_slugs=payload.get('category_slugs'),
            include_prices=payload.get('include_prices', True),
            include_descriptions=payload.get('include_descriptions', False),
            custom_title=payload.get('custom_title'),
            custom_subtitle=payload.get('custom_subtitle'),
            custom_slogan=payload.get('custom_slogan'),
            custom_description=payload.get('custom_description'),
            branch=branch,
            force=bool(payload.get('force', False)),
            cache_key=payload.get('cache_key'),
        )
