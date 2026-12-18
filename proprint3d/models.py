from django.db import models
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db.models.signals import post_save, post_delete, m2m_changed
from django.dispatch import receiver
from django.utils.functional import cached_property
from django.utils.text import slugify
from django.core.files.base import ContentFile
from .storage import media_or_private_storage, move_stored_file_privacy
import io
import os
import re
from urllib.parse import quote
from PIL import Image, ImageOps


def _get_product_file_base_name(product):
    """Devuelve el nombre base (slug seguro) para los archivos de un producto."""
    base = ''
    if product is not None:
        base = (getattr(product, 'slug', '') or '').strip()
        if not base:
            base = slugify(getattr(product, 'title', '') or '')
        if not base and getattr(product, 'pk', None):
            base = f"producto-{product.pk}"
    base = (base or 'producto')[:120].rstrip('-')
    return base or 'producto'


def _build_unique_product_path(folder, base_name, ext, storage, numbered=False):
    """
    Construye una ruta única dentro de `folder` usando `base_name` y `ext`.
    Si `numbered=True`, empieza en `-1`, `-2`, ...; si `False`, intenta primero sin número.
    """
    from .storage import PRIVATE_PREFIX

    clean_ext = (ext or '').lower()
    if clean_ext and not clean_ext.startswith('.'):
        clean_ext = f'.{clean_ext}'

    def _exists_anywhere(rel_path):
        if storage.exists(rel_path):
            return True
        if storage is media_or_private_storage and storage.exists(f"{PRIVATE_PREFIX}{rel_path}"):
            return True
        return False

    if not numbered:
        candidate = f"{folder}/{base_name}{clean_ext}"
        if not _exists_anywhere(candidate):
            return candidate

    counter = 1
    while True:
        candidate = f"{folder}/{base_name}-{counter}{clean_ext}"
        if not _exists_anywhere(candidate):
            return candidate
        counter += 1


def product_main_image_upload_to(instance, filename):
    _, ext = os.path.splitext(filename or '')
    base_name = _get_product_file_base_name(instance)
    return _build_unique_product_path('products', base_name, ext or '.jpg', media_or_private_storage, numbered=False)


def product_model_file_upload_to(instance, filename):
    _, ext = os.path.splitext(filename or '')
    base_name = _get_product_file_base_name(instance)
    storage = instance._meta.get_field('model_file').storage
    return _build_unique_product_path('models_3d', base_name, ext, storage, numbered=False)


def product_file_upload_to(instance, filename):
    _, ext = os.path.splitext(filename or '')
    base_name = _get_product_file_base_name(getattr(instance, 'product', None))
    storage = instance._meta.get_field('file').storage
    return _build_unique_product_path('models_3d', base_name, ext, storage, numbered=True)


def product_gallery_image_upload_to(instance, filename):
    _, ext = os.path.splitext(filename or '')
    base_name = _get_product_file_base_name(getattr(instance, 'product', None))
    return _build_unique_product_path('products/gallery', base_name, ext or '.jpg', media_or_private_storage, numbered=True)

def compress_image_field(image_field, max_width=1200, quality=80):
    """
    Comprime y redimensiona una imagen usando Pillow.
    Devuelve True si se ha modificado, False si no (ej. si no hay imagen).
    """
    if not image_field:
        return False
        
    try:
        # Abrir imagen original, aplicar orientación EXIF y descartar metadatos
        img = Image.open(image_field)
        img = ImageOps.exif_transpose(img)

        # Convertir cualquier modo no compatible con JPEG (RGBA, P, LA, CMYK, etc.) a RGB
        if img.mode != 'RGB':
            img = img.convert('RGB')

        # Redimensionar si es muy grande
        if img.width > max_width:
            output_size = (max_width, int((max_width / img.width) * img.height))
            img = img.resize(output_size, Image.Resampling.LANCZOS)

        # Limpiar cualquier metadato residual (EXIF, XMP, IPTC, C2PA, info de IA/software)
        img.info.clear()

        # Guardar en memoria como JPEG limpio sin metadatos
        output_io = io.BytesIO()
        img.save(output_io, format='JPEG', quality=quality, optimize=True)
        
        # Cambiar el archivo en el campo (con extensión .jpg)
        file_name = os.path.splitext(image_field.name)[0] + '.jpg'
        image_field.save(file_name, ContentFile(output_io.getvalue()), save=False)
        return True
    except Exception as e:
        # En caso de error, no modificamos la imagen original
        print("Error comprimiendo imagen:", e)
        return False

# =====================================================================
# MODELO: Branch
# Propósito: Soporte multi-sede (España Peninsular vs Canarias, etc.).
# Permite asociar canales de contacto (WhatsApp/Teléfono) y segmentar
# pedidos y clientes en el CRM por delegación.
# =====================================================================
class Branch(models.Model):
    name = models.CharField(max_length=100, help_text="Nombre de la sede (ej. España, Canarias)")
    slug = models.SlugField(max_length=50, unique=True, help_text="Identificador único (ej. espana, canarias)")
    whatsapp = models.CharField(max_length=20, default="34621042622", help_text="WhatsApp con prefijo (sin + ni espacios)")
    phone = models.CharField(max_length=30, default="+34 621 04 26 22", help_text="Teléfono visible")
    email = models.EmailField(blank=True, default="proprint3d.es@gmail.com", help_text="Email de contacto")
    greeting_name = models.CharField(max_length=100, default="ProPrint3D", help_text="Nombre en saludos (ej. ProPrint3D, ProPrint3D Canarias)")
    address = models.CharField(max_length=250, blank=True, default='', help_text="Dirección física de la sede")
    city = models.CharField(max_length=100, blank=True, default='', help_text="Ciudad o ubicación (ej. Santa Cruz de Tenerife)")
    google_calendar_id = models.CharField(max_length=255, blank=True, default='', help_text="ID del calendario de Google de esta sede")
    is_main = models.BooleanField(default=False, help_text="Marcar como sede principal por defecto")
    is_active = models.BooleanField(default=True, help_text="Indica si la sede está activa")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Sede / Sucursal'
        verbose_name_plural = 'Sedes / Sucursales'
        ordering = ['-is_main', 'name']

    def __str__(self):
        return f"{self.name} {'(Principal)' if self.is_main else ''}".strip()

    @property
    def display_location(self):
        if self.address and self.city:
            return f"{self.address}, {self.city}"
        if self.city:
            return self.city
        if self.address:
            return self.address
        return "Santa Cruz de Tenerife (Canarias, España)" if self.slug == 'canarias' else "Lliçà d'Amunt (Barcelona, España)"

    @property
    def display_phone_national(self):
        # Formato de 9 dígitos para el catálogo (ej: 697 868 621)
        import re
        digits = re.sub(r'[^0-9]', '', self.whatsapp or self.phone)
        if len(digits) >= 9:
            last9 = digits[-9:]
            return f"{last9[:3]} {last9[3:6]} {last9[6:]}"
        return self.phone


# =====================================================================
# MODELO: UserProfile
# Propósito: Vincular a cada usuario del CRM su sucursal de trabajo.
# =====================================================================
class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    branch = models.ForeignKey(
        Branch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='users',
        help_text="Sede asignada. Si es nula o superusuario, puede acceder según permisos."
    )
    auto_whatsapp_popup = models.BooleanField(
        default=True,
        help_text="Mostrar pop-up automático de WhatsApp al cambiar el estado de un pedido."
    )

    class Meta:
        verbose_name = 'Perfil de Usuario'
        verbose_name_plural = 'Perfiles de Usuario'

    def __str__(self):
        branch_name = self.branch.name if self.branch else "Acceso Global"
        return f"{self.user.username} - {branch_name}"


@receiver(post_save, sender=User)
def create_or_save_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.get_or_create(user=instance)
    else:
        if not hasattr(instance, 'profile'):
            UserProfile.objects.create(user=instance)


# =====================================================================
# MODELO: Category
# Propósito: Agrupar los productos (piezas 3D) en distintas familias
# o categorías lógicas (ej: "Soportes", "Figuras", "Mecánica").
# Razón de la estructura: Permite un filtrado sencillo en el front-end.
# =====================================================================
class Category(models.Model):
    # 'name': Nombre visible de la categoría
    name = models.CharField(max_length=100, unique=True)
    # 'slug': Versión URL-friendly del nombre para usar en las rutas
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    # 'description': Texto opcional para describir el tipo de piezas
    description = models.TextField(blank=True, null=True)
    # 'is_private': Si es True, la categoría, sus productos e imágenes solo son visibles para admins
    is_private = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Si está activa, esta categoría y sus productos/imágenes solo son visibles para administradores.",
    )

    def save(self, *args, **kwargs):
        """
        Sobrescribe el método save para auto-generar el slug
        a partir del nombre si no se ha proporcionado uno.
        """
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

# =====================================================================
# MODELO: Product
# Propósito: Representa una pieza de impresión 3D disponible en el catálogo.
# Razón de la estructura: Almacena todos los metadatos necesarios tanto
# para su visualización (título, imagen, precio) como para el cálculo 
# de presupuestos (peso, tiempo de impresión).
# =====================================================================
class Product(models.Model):
    categories = models.ManyToManyField(Category, blank=True, related_name='products')
    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True, blank=True)
    description = models.TextField()
    main_image = models.ImageField(upload_to=product_main_image_upload_to, storage=media_or_private_storage, blank=True, null=True)
    dimensions = models.CharField(max_length=100, blank=True, null=True, help_text="Ej: 10x10x15 cm")
    
    # Precios y métricas
    price = models.DecimalField(max_digits=10, decimal_places=2) # Precio de venta al público
    is_on_sale = models.BooleanField(default=False, help_text="¿Está de oferta?")
    sale_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Precio rebajado")
    
    weight_grams = models.FloatField(null=True, blank=True, help_text="Peso estimado en gramos (incluyendo soportes)")
    print_time_hours = models.FloatField(null=True, blank=True, help_text="Tiempo de impresión en horas (ej. 2)")
    print_time_minutes = models.IntegerField(null=True, blank=True, help_text="Tiempo de impresión extra en minutos (ej. 30)")
    extra_costs = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Otros costes (Pintura, cajas, etc. en €)")
    
    # Metadatos externos
    makerworld_url = models.URLField(blank=True, null=True, help_text="Enlace original si proviene de MakerWorld")
    wallapop_ad_title = models.CharField(max_length=200, blank=True, default='', help_text="Título del anuncio para Wallapop (uso interno)")
    wallapop_ad_text = models.TextField(blank=True, default='', help_text="Texto del anuncio para Wallapop (uso interno)")
    vinted_ad_title = models.CharField(max_length=200, blank=True, default='', help_text="Título del anuncio para Vinted (uso interno)")
    vinted_ad_text = models.TextField(blank=True, default='', help_text="Texto del anuncio para Vinted (uso interno)")

    # Metadatos especializados para sección/recomendador de Fidget Toys (opcionales)
    FIDGET_TYPE_CHOICES = [
        ('clicker', 'Clicker (tipo teclado mecánico)'),
        ('slider', 'Slider / Deslizante / Infinito'),
        ('gear_spinner', 'Engranajes / Spinner'),
        ('articulated', 'Articulado / Flexi'),
        ('passthrough', 'Passthrough / Espiral hipnótica'),
    ]
    FIDGET_NOISE_CHOICES = [
        ('silent', 'Silencioso (cero ruido)'),
        ('soft', 'Suave (susurro / roce leve)'),
        ('loud', 'Clicky (sonoro / ASMR)'),
    ]
    FIDGET_USE_CASE_CHOICES = [
        ('desk', 'Escritorio / Casa'),
        ('pocket', 'Bolsillo / Portátil'),
        ('both', 'Ambos (escritorio y bolsillo)'),
    ]
    FIDGET_FOCUS_GOAL_CHOICES = [
        ('concentration', 'Concentración / Estudio / Trabajo'),
        ('stress', 'Aliviar estrés / Ansiedad'),
        ('gift', 'Regalo / Colección curiosa'),
    ]
    fidget_type = models.CharField(max_length=30, choices=FIDGET_TYPE_CHOICES, blank=True, default='')
    fidget_noise_level = models.CharField(max_length=20, choices=FIDGET_NOISE_CHOICES, blank=True, default='')
    fidget_use_case = models.CharField(max_length=20, choices=FIDGET_USE_CASE_CHOICES, blank=True, default='')
    fidget_focus_goal = models.CharField(max_length=20, choices=FIDGET_FOCUS_GOAL_CHOICES, blank=True, default='')
    
    # Archivo 3D privado (STL, 3MF, STEP, etc) accesible solo por administradores
    model_file = models.FileField(
        upload_to=product_model_file_upload_to, 
        blank=True, 
        null=True, 
        help_text="Archivo 3D (.stl, .3mf, .step, .zip) accesible solo por administradores"
    )

    # Estados y auditoría
    CATALOG_STATUS_CHOICES = [
        ('published', 'Publicado en catálogo'),
        ('pending', 'Pendiente de catálogo'),
        ('hidden', 'Oculto'),
    ]
    is_pack = models.BooleanField(default=False, help_text="¿Es un pack compuesto de varias piezas o productos?")
    is_active = models.BooleanField(default=True, db_index=True, help_text="¿Visible en el catálogo?")
    catalog_status = models.CharField(max_length=20, choices=CATALOG_STATUS_CHOICES, default='published', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def wallapop_ad_copy_text(self):
        """Devuelve descripción + título de Wallapop listos para copiar."""
        parts = [p for p in ((self.wallapop_ad_text or '').strip(), (self.wallapop_ad_title or '').strip()) if p]
        return '\n\n'.join(parts)

    @property
    def vinted_ad_copy_text(self):
        """Devuelve descripción + título de Vinted listos para copiar."""
        parts = [p for p in ((self.vinted_ad_text or '').strip(), (self.vinted_ad_title or '').strip()) if p]
        return '\n\n'.join(parts)

    @property
    def model_file_name(self):
        if self.model_file:
            import os
            return os.path.basename(self.model_file.name)
        return None


    @property
    def model_file_extension(self):
        if self.model_file:
            import os
            _, ext = os.path.splitext(self.model_file.name)
            return ext.lower().replace('.', '')
        return ''

    @property
    def category(self):
        """Devuelve la primera categoría asignada para compatibilidad regresiva."""
        return self.categories.first()

    @property
    def category_names(self):
        """Devuelve los nombres de las categorías separados por comas."""
        return ", ".join(c.name for c in self.categories.all())

    @property
    def is_in_private_category(self):
        """Indica si el producto pertenece a al menos una categoría privada."""
        if not self.pk:
            return False
        return self.categories.filter(is_private=True).exists()

    def sync_media_privacy(self):
        """
        Mueve main_image y las imágenes de galería entre MEDIA_ROOT y PRIVATE_MEDIA_ROOT
        en función de si el producto pertenece a alguna categoría privada.
        """
        if not self.pk:
            return
        make_private = self.is_in_private_category
        if self.main_image and self.main_image.name:
            new_name = move_stored_file_privacy(self.main_image, make_private)
            if new_name:
                Product.objects.filter(pk=self.pk).update(main_image=new_name)
                self.main_image.name = new_name
        for img in self.images.all():
            if img.image and img.image.name:
                new_img_name = move_stored_file_privacy(img.image, make_private)
                if new_img_name:
                    ProductImage.objects.filter(pk=img.pk).update(image=new_img_name)

    def save(self, *args, **kwargs):
        """
        Sobrescribe save para asegurar que siempre haya un slug único 
        y comprimir la imagen principal si ha cambiado.
        """
        if not self.slug:
            original_slug = slugify(self.title)
            queryset = Product.objects.all()
            if self.pk:
                queryset = queryset.exclude(pk=self.pk)
            
            slug = original_slug
            counter = 1
            while queryset.filter(slug=slug).exists():
                slug = f"{original_slug}-{counter}"
                counter += 1
            self.slug = slug
            
        # Comprimir imagen solo si es nueva o ha cambiado
        do_compress = False
        if self.main_image:
            if not self.pk:
                do_compress = True
            else:
                try:
                    old = Product.objects.get(pk=self.pk)
                    if old.main_image != self.main_image:
                        do_compress = True
                except Product.DoesNotExist:
                    do_compress = True
                    
        if do_compress:
            compress_image_field(self.main_image)

        # Mantener coherencia entre catalog_status e is_active
        if self.is_active:
            self.catalog_status = 'published'
        elif self.catalog_status == 'published':
            self.catalog_status = 'hidden'

        super().save(*args, **kwargs)
        if self.main_image and self.main_image.name and self.is_in_private_category:
            self.sync_media_privacy()

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse('product_detail', kwargs={'slug': self.slug})

    def calculate_production_cost(self):
        """
        Calcula el coste de producción igual que la calculadora JS:
        Filamento + Energía + Desgaste + 15% Margen + Extras
        """
        w = float(self.weight_grams or 0)
        h = float(self.print_time_hours or 0)
        m = float(self.print_time_minutes or 0)
        extra = float(self.extra_costs or 0)
        
        total_hours = h + (m / 60)
        
        if w > 0 and total_hours > 0:
            cost_filament = 0.02 * w
            cost_energy = 0.15 * 0.12 * total_hours
            cost_wear = 0.30 * total_hours
            
            cost_subtotal = cost_filament + cost_energy + cost_wear
            error_margin = cost_subtotal * 0.15
            
            return round(cost_subtotal + error_margin + extra, 2)
        return 0.0

    @property
    def effective_price(self):
        """Precio de venta vigente (oferta si está activa, o precio base)."""
        if self.is_on_sale and self.sale_price is not None:
            return self.sale_price
        return self.price

    @property
    def pack_individual_total(self):
        """Suma de precios individuales cuando todas las piezas del pack pertenecen al catálogo."""
        if not self.is_pack:
            return None
        items = list(self.pack_items.select_related('product').all())
        if not items or any(it.product is None for it in items):
            return None
        from decimal import Decimal
        total = sum((it.product.effective_price or Decimal('0.00')) * (it.quantity or 1) for it in items)
        return round(total, 2)

    @property
    def pack_savings(self):
        """Ahorro del cliente frente a comprar las piezas sueltas del catálogo."""
        indiv = self.pack_individual_total
        if indiv is None or self.effective_price is None:
            return None
        diff = indiv - self.effective_price
        return round(diff, 2) if diff > 0 else None

    def __str__(self):
        return self.title


# =====================================================================
# MODELO: ProductPackItem
# Propósito: Pieza o producto incluido dentro de un Pack (Product.is_pack=True).
# Admite tanto productos existentes del catálogo como piezas personalizadas
# que no están publicadas individualmente en el catálogo.
# =====================================================================
class ProductPackItem(models.Model):
    pack = models.ForeignKey(Product, related_name='pack_items', on_delete=models.CASCADE)
    product = models.ForeignKey(
        Product,
        related_name='included_in_packs',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Producto del catálogo (vacío si es una pieza exclusiva del pack)"
    )
    title = models.CharField(max_length=200, help_text="Nombre de la pieza dentro del pack")
    quantity = models.PositiveIntegerField(default=1)
    weight_grams = models.FloatField(null=True, blank=True, default=0.0)
    print_time_hours = models.FloatField(null=True, blank=True, default=0.0)
    print_time_minutes = models.IntegerField(null=True, blank=True, default=0)
    extra_costs = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0.00)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Pieza de Pack'
        verbose_name_plural = 'Piezas de Pack'

    def __str__(self):
        return f"{self.quantity}x {self.title} ({self.pack.title})"

# =====================================================================
# MODELO: ProductFile
# Propósito: Permite adjuntar múltiples archivos de fabricación (3MF, STL,
# STEP, tipografías TTF/OTF/WOFF, etc.) a un producto. Acceso solo admins.
# =====================================================================
class ProductFile(models.Model):
    FILE_TYPE_CHOICES = [
        ('3d', 'Modelo 3D'),
        ('font', 'Tipografía'),
        ('archive', 'Comprimido'),
        ('other', 'Otro'),
    ]
    FONT_EXTENSIONS = {'ttf', 'otf', 'woff', 'woff2'}
    MODEL_3D_EXTENSIONS = {'stl', '3mf', 'step', 'stp', 'obj'}
    ARCHIVE_EXTENSIONS = {'zip', 'rar', '7z'}

    product = models.ForeignKey(Product, related_name='files', on_delete=models.CASCADE)
    file = models.FileField(upload_to=product_file_upload_to)
    original_name = models.CharField(max_length=255, blank=True, default='')
    file_type = models.CharField(max_length=20, choices=FILE_TYPE_CHOICES, default='3d')
    label = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['file_type', 'id']

    @property
    def file_name(self):
        if self.original_name:
            return self.original_name
        if self.file:
            import os
            return os.path.basename(self.file.name)
        return ''

    @property
    def extension(self):
        name = self.file_name or (self.file.name if self.file else '')
        if name:
            import os
            _, ext = os.path.splitext(name)
            return ext.lower().replace('.', '')
        return ''

    @classmethod
    def detect_file_type(cls, filename):
        import os
        _, ext = os.path.splitext(filename or '')
        ext = ext.lower().replace('.', '')
        if ext in cls.FONT_EXTENSIONS:
            return 'font'
        if ext in cls.MODEL_3D_EXTENSIONS:
            return '3d'
        if ext in cls.ARCHIVE_EXTENSIONS:
            return 'archive'
        return 'other'

    def save(self, *args, **kwargs):
        raw_name = self.original_name or (self.file.name if self.file else '')
        self.file_type = self.detect_file_type(raw_name)
        super().save(*args, **kwargs)
        if self.file and self.file.name:
            final_name = os.path.basename(self.file.name)
            if self.original_name != final_name:
                self.original_name = final_name
                ProductFile.objects.filter(pk=self.pk).update(original_name=final_name)

    def __str__(self):
        return f"{self.file_name} ({self.product.title})"


# =====================================================================
# MODELO: ProductImage
# Propósito: Almacena múltiples imágenes para crear galerías/carruseles.
# =====================================================================
class ProductImage(models.Model):
    product = models.ForeignKey(Product, related_name='images', on_delete=models.CASCADE)
    image = models.ImageField(upload_to=product_gallery_image_upload_to, storage=media_or_private_storage)
    is_cover = models.BooleanField(default=False, help_text="¿Es la imagen principal?")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        """
        Si esta imagen es la portada, asegura que las demás del producto no lo sean.
        Además comprime la imagen al subirla.
        """
        if self.is_cover:
            ProductImage.objects.filter(product=self.product).update(is_cover=False)
            
        # Comprimir imagen solo si es nueva o ha cambiado
        do_compress = False
        if self.image:
            if not self.pk:
                do_compress = True
            else:
                try:
                    old = ProductImage.objects.get(pk=self.pk)
                    if old.image != self.image:
                        do_compress = True
                except ProductImage.DoesNotExist:
                    do_compress = True
                    
        if do_compress:
            compress_image_field(self.image)
            
        super().save(*args, **kwargs)
        if self.product_id and self.image and self.image.name and self.product.is_in_private_category:
            new_name = move_stored_file_privacy(self.image, True)
            if new_name:
                ProductImage.objects.filter(pk=self.pk).update(image=new_name)
                self.image.name = new_name

    def __str__(self):
        return f"Imagen para {self.product.title}"

# =====================================================================
# MODELO: TrophyGalleryItem
# Propósito: Muestrario fotográfico de trofeos, medallas y placas personalizadas.
# Permite subir fotos con información básica sin necesidad de crear un producto completo.
# =====================================================================
class TrophyGalleryItem(models.Model):
    CATEGORY_CHOICES = (
        ('trofeo', 'Trofeo'),
        ('medalla', 'Medalla'),
        ('placa', 'Placa conmemorativa'),
        ('especial', 'Diseño Especial / Torneo'),
    )

    title = models.CharField(max_length=150, help_text="Ej: Trofeo Pádel Oro con Peana")
    category_type = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='trofeo')
    image = models.ImageField(upload_to='trophies_gallery/')
    description = models.CharField(max_length=255, blank=True, null=True, help_text="Breve descripción o detalle del trabajo")
    order = models.PositiveIntegerField(default=0, help_text="Orden de visualización")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', '-created_at']
        verbose_name = 'Trofeo de Galería'
        verbose_name_plural = 'Trofeos de Galería'

    def save(self, *args, **kwargs):
        if self.image:
            do_compress = False
            if not self.pk:
                do_compress = True
            else:
                try:
                    old = TrophyGalleryItem.objects.get(pk=self.pk)
                    if old.image != self.image:
                        do_compress = True
                except TrophyGalleryItem.DoesNotExist:
                    do_compress = True
            if do_compress:
                compress_image_field(self.image)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"[{self.get_category_type_display()}] {self.title}"


# =====================================================================
# MODELO: Quote
# Propósito: Cabecera para almacenar presupuestos generados a clientes.
# Razón de la estructura: Permite guardar el estado de una negociación,
# asociarlo a un cliente y calcular los totales desde las líneas hijas.
# =====================================================================
class Quote(models.Model):
    STATUS_CHOICES = (
        ('Draft', 'Borrador'),
        ('Sent', 'Enviado'),
        ('Accepted', 'Aceptado'),
    )
    client_name = models.CharField(max_length=150)
    client_contact = models.CharField(max_length=150, help_text="Email o Teléfono")
    created_at = models.DateTimeField(auto_now_add=True)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    include_tax = models.BooleanField(default=False)
    tax_name = models.CharField(max_length=50, default="IVA incl.")
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=21.00)
    tax_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    total_price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Draft')
    notes = models.TextField(blank=True, null=True)
    branch = models.ForeignKey(Branch, on_delete=models.SET_NULL, null=True, blank=True, related_name='quotes', help_text="Sede que emite el presupuesto")

    def update_total(self):
        """
        Método para recalcular el precio total del presupuesto sumando
        los costes calculados de cada QuoteItem asociado.
        Se llama cada vez que se modifica una línea.
        """
        # Sumamos 'calculated_cost' de todos los items
        total_items = sum((item.calculated_cost or 0) for item in self.items.all())
        self.subtotal = total_items
        
        if self.include_tax:
            self.tax_amount = (self.subtotal * self.tax_percentage) / 100
            self.total_price = self.subtotal + self.tax_amount
        else:
            self.tax_amount = 0
            self.total_price = self.subtotal
            
        self.save()

    def save(self, *args, **kwargs):
        import re
        if self.phone:
            self.phone = re.sub(r'\s+', '', str(self.phone))
        if not self.branch_id:
            main_b = Branch.objects.filter(is_main=True).first()
            if main_b:
                self.branch = main_b
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Quote #{self.id} - {self.client_name}"

# =====================================================================
# MODELO: QuoteItem
# Propósito: Línea de detalle de un presupuesto (piezas solicitadas).
# Razón de la estructura: Un ítem puede referenciar a un 'Product'
# del catálogo o ser una pieza 'custom' (sin FK). Por eso 'product'
# puede ser nulo, usando 'custom_title' en su lugar.
# =====================================================================
class QuoteItem(models.Model):
    quote = models.ForeignKey(Quote, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    custom_title = models.CharField(max_length=200, blank=True, null=True, help_text="Usar si no es un producto del catálogo")
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    calculated_cost = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True)

    def save(self, *args, **kwargs):
        """
        Antes de guardar, calcula el coste total de esta línea
        (precio unitario * cantidad).
        """
        # Lógica matemática: multiplicar unit_price x quantity
        if self.unit_price is not None and self.quantity is not None:
            self.calculated_cost = self.unit_price * self.quantity
        else:
            self.calculated_cost = 0
            
        # Si se seleccionó un producto y no se dio título custom, usar el del producto
        if self.product and not self.custom_title:
            self.custom_title = self.product.title
            
        super().save(*args, **kwargs)
        # Actualizamos el total de la cabecera del presupuesto
        self.quote.update_total()

    def __str__(self):
        return f"{self.quantity}x {self.custom_title}"

# =====================================================================
# MODELO: Customer
# Propósito: Guardar los datos de clientes fijos o habituales para
# agilizar pedidos, etiquetado térmico y trazabilidad comercial.
# =====================================================================
class Customer(models.Model):
    name = models.CharField(max_length=150, help_text="Nombre y apellidos del cliente o razón social")
    company_name = models.CharField(max_length=150, blank=True, null=True, default='', help_text="Empresa (opcional)")
    vat_number = models.CharField(max_length=50, blank=True, null=True, default='', help_text="DNI, NIF o CIF (opcional)")
    
    phone = models.CharField(max_length=50, blank=True, null=True, default='', help_text="Teléfono / WhatsApp")
    email = models.EmailField(blank=True, null=True, default='', help_text="Correo electrónico")
    
    # Dirección de Envío completa
    address = models.CharField(max_length=250, blank=True, null=True, default='', help_text="Calle, número, piso, puerta")
    postal_code = models.CharField(max_length=20, blank=True, null=True, default='', help_text="Código postal")
    city = models.CharField(max_length=100, blank=True, null=True, default='', help_text="Localidad / Municipio")
    province = models.CharField(max_length=100, blank=True, null=True, default='', help_text="Provincia")
    delivery_notes = models.CharField(max_length=250, blank=True, null=True, default='', help_text="Notas para el repartidor (opcional)")
    
    platform = models.CharField(max_length=50, blank=True, null=True, default='WhatsApp', help_text="Canal habitual (Wallapop, Vinted, WhatsApp, etc.)")
    platform_username = models.CharField(max_length=100, blank=True, null=True, default='', help_text="Usuario en la plataforma (ej. @usuario)")
    notes = models.TextField(blank=True, null=True, default='', help_text="Notas internas sobre el cliente")
    branch = models.ForeignKey(Branch, on_delete=models.SET_NULL, null=True, blank=True, related_name='customers', help_text="Sede habitual del cliente")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Cliente'
        verbose_name_plural = 'Clientes'

    def save(self, *args, **kwargs):
        import re
        if self.phone:
            self.phone = re.sub(r'\s+', '', str(self.phone))
        if not self.branch_id:
            main_b = Branch.objects.filter(is_main=True).first()
            if main_b:
                self.branch = main_b
        super().save(*args, **kwargs)

    def __str__(self):
        city_suffix = f" ({self.city})" if self.city else ""
        return f"{self.name}{city_suffix}"

    @property
    def full_address(self):
        parts = []
        if self.address:
            parts.append(self.address)
        loc = []
        if self.postal_code:
            loc.append(self.postal_code)
        if self.city:
            loc.append(self.city)
        if self.province and self.city and self.province.strip().lower() != self.city.strip().lower():
            loc.append(f"({self.province})")
        elif self.province and not self.city:
            loc.append(f"({self.province})")
        if loc:
            parts.append(" ".join(loc))
        return "\n".join(parts)

    @property
    def whatsapp_url(self):
        if not self.phone:
            return None
        import re
        clean = re.sub(r'[^\d+]', '', self.phone)
        if not clean:
            return None
        if not clean.startswith('+'):
            if clean.startswith('34') and len(clean) == 11:
                clean = '+' + clean
            elif len(clean) == 9:
                clean = '+34' + clean
            else:
                clean = '+' + clean
        return f"https://wa.me/{clean.replace('+', '')}"

    @property
    def total_orders(self):
        return self.orders.count()

    @property
    def total_spent(self):
        import decimal
        from django.db.models import Sum
        val = self.orders.aggregate(Sum('price'))['price__sum']
        return val or decimal.Decimal('0.00')


# =====================================================================
# MODELO: Filament
# Propósito: Inventario de filamentos y bobinas por sede (Spoolman nativo).
# Identificación física por número (#4) para rotular la bobina,
# control de stock de bobinas cerradas/abiertas y alertas de stock mínimo.
# =====================================================================
class Filament(models.Model):
    branch = models.ForeignKey(Branch, on_delete=models.CASCADE, related_name='filaments', help_text="Sede / Almacén al que pertenece el filamento")
    code = models.PositiveIntegerField(help_text="Número identificador físico para rotular la bobina (ej. 4)")
    brand = models.CharField(max_length=50, help_text="Marca del filamento (ej. eSun, Elegoo, Bambu Lab, Sunlu)")
    material = models.CharField(max_length=30, default='PLA', help_text="Tipo de material (PLA, PETG, TPU, ABS, ASA, etc.)")
    color_name = models.CharField(max_length=50, help_text="Nombre del color (ej. Blanco, Negro, Gris, Rojo)")
    color_hex = models.CharField(max_length=7, default='#808080', help_text="Código hexadecimal del color para visualización (ej. #808080)")
    
    # Stock de bobinas
    spools_closed = models.PositiveIntegerField(default=0, help_text="Bobinas precintadas / cerradas en stock")
    spools_opened = models.PositiveIntegerField(default=1, help_text="Bobinas abiertas / en uso en el taller")
    
    # Alerta de stock mínimo de bobinas cerradas
    min_closed_alert = models.PositiveIntegerField(default=1, help_text="Umbral de alerta si quedan X o menos bobinas cerradas")
    
    cost_per_kg = models.DecimalField(max_digits=6, decimal_places=2, default=20.00, help_text="Coste aproximado por kilogramo (€)")
    notes = models.CharField(max_length=250, blank=True, null=True, default='', help_text="Notas técnicas (temperatura, secado, ubicación...)")
    is_active = models.BooleanField(default=True, help_text="¿Activo para usar en nuevos pedidos?")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Filamento'
        verbose_name_plural = 'Filamentos'
        unique_together = ('branch', 'code')
        ordering = ['code']

    def __str__(self):
        return f"#{self.code} {self.brand} {self.material} - {self.color_name} ({self.branch.name})"

    @property
    def display_name(self):
        return f"#{self.code} {self.brand} {self.material} {self.color_name}"

    @property
    def is_low_stock(self):
        """Indica si el stock de bobinas cerradas está en o por debajo del umbral de alerta."""
        return self.spools_closed <= self.min_closed_alert

    @property
    def total_spools(self):
        return self.spools_closed + self.spools_opened


# =====================================================================
# MODELO: Order
# Propósito: Mini-CRM para control de pedidos.
# Razón de la estructura: Separado de los presupuestos para enfocarse en 
# ventas cerradas y rentabilidad por plataforma y envío.
# =====================================================================
class Order(models.Model):
    STATUS_CHOICES = [
        ('Presupuestado', 'Presupuestado'),
        ('En proceso', 'En proceso'),
        ('Realizado', 'Realizado'),
        ('Enviado', 'Enviado'),
        ('Entregado', 'Entregado'),
        ('Cobrado', 'Cobrado'),
        ('Cancelado', 'Cancelado')
    ]
    
    PLATFORM_CHOICES = [
        ('Wallapop', 'Wallapop'),
        ('Wallapop Elyest', 'Wallapop Elyest'),
        ('Vinted', 'Vinted'),
        ('Web', 'Web'),
        ('WhatsApp', 'WhatsApp'),
        ('Otro', 'Otro')
    ]
    
    SHIPPING_CHOICES = [
        ('Inpost', 'Inpost'),
        ('Vinted Go', 'Vinted Go'),
        ('Correos', 'Correos'),
        ('GLS', 'GLS'),
        ('En mano', 'En mano'),
        ('Otro', 'Otro')
    ]

    PAYMENT_METHOD_CHOICES = [
        ('Efectivo', 'Efectivo'),
        ('Bizum', 'Bizum'),
        ('Vinted', 'Vinted'),
        ('Wallapop', 'Wallapop'),
        ('Wallapop Elyest', 'Wallapop Elyest'),
        ('Transferencia', 'Transferencia bancaria'),
        ('Web', 'Web / Tarjeta'),
        ('Otro', 'Otro')
    ]

    order_date = models.DateField(db_index=True, help_text="Fecha de Pedido")
    quantity = models.IntegerField(default=1, help_text="Cantidad")
    
    # Puede estar linkado a un producto, pero permitimos nombre libre si es un custom
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    description = models.CharField(max_length=250, blank=True, null=True, help_text="Descripción del Pedido (Ej. Fiat Panda Rally)")
    
    # Cliente fijo vinculado (opcional para mantener retrocompatibilidad total)
    customer = models.ForeignKey(Customer, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders', help_text="Cliente fijo vinculado")
    branch = models.ForeignKey(Branch, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders', help_text="Sede responsable del pedido")
    
    client_name = models.CharField(max_length=150, help_text="Nombre de la Persona")
    client_contact = models.CharField(max_length=150, blank=True, null=True, default='', help_text="Email, teléfono o usuario de contacto")
    client_phone = models.CharField(max_length=50, blank=True, null=True, default='', help_text="Teléfono / WhatsApp")
    client_email = models.EmailField(blank=True, null=True, default='', help_text="Correo electrónico")
    
    # Datos de entrega y dirección específica para este pedido
    shipping_address = models.CharField(max_length=250, blank=True, null=True, default='', help_text="Dirección de envío completa")
    shipping_postal_code = models.CharField(max_length=20, blank=True, null=True, default='', help_text="Código Postal")
    shipping_city = models.CharField(max_length=100, blank=True, null=True, default='', help_text="Localidad / Municipio")
    shipping_province = models.CharField(max_length=100, blank=True, null=True, default='', help_text="Provincia")
    
    # Integración y logística con Correos
    correos_service = models.CharField(max_length=50, blank=True, null=True, default='Carta Certificada', help_text="Servicio de Correos (Carta Certificada, Paq Ligero, Paq Estándar, etc.)")
    tracking_number = models.CharField(max_length=100, blank=True, null=True, default='', help_text="Número de seguimiento / Tracking de Correos")
    shipping_label = models.FileField(upload_to='shipping_labels/', blank=True, null=True, help_text="Etiqueta de envío adjunta (Wallapop, Vinted, etc.)")
    shipping_package_weight = models.IntegerField(default=100, help_text="Peso total estimado en gramos con embalaje")
    shipping_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Coste real del envío en Correos (€)")
    shipping_cost_paid_by = models.CharField(max_length=20, default='client', choices=[('client', 'Cliente'), ('seller', 'Vendedor (ProPrint3D)')], help_text="¿Quién asume el coste del envío?")
    include_shipping_in_total = models.BooleanField(default=False, help_text="¿Añadir el coste del envío al presupuesto total?")
    
    # Métricas de fabricación y costes por unidad
    weight_grams = models.FloatField(null=True, blank=True, help_text="Peso estimado en gramos por unidad")
    print_time_hours = models.FloatField(null=True, blank=True, help_text="Horas de impresión por unidad")
    print_time_minutes = models.IntegerField(null=True, blank=True, help_text="Minutos extra de impresión por unidad")
    extra_costs = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0.00, help_text="Otros costes por unidad (€)")
    
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0.00, help_text="Coste Unitario Producción (€)")
    total_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Coste Total Producción (€)")
    
    # Precios cobrados
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Precio Unitario Cobrado (€)")
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Precio Final Cobrado (€)")
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Presupuestado', db_index=True)
    hide_until_approved = models.BooleanField(default=False, help_text="Ocultar en el Kanban mientras esté en Presupuestado")
    deadline = models.DateField(null=True, blank=True, help_text="Fecha límite")
    hand_delivery_datetime = models.DateTimeField(null=True, blank=True, help_text="Fecha y hora prevista de entrega en mano")
    google_calendar_event_id = models.CharField(max_length=255, blank=True, default='', help_text="ID del evento en Google Calendar")
    
    # Fechas de seguimiento de estado
    shipped_date = models.DateField(null=True, blank=True, help_text="Fecha de Envío")
    delivered_date = models.DateField(null=True, blank=True, help_text="Fecha de Entrega")
    paid_date = models.DateField(null=True, blank=True, help_text="Fecha de Cobro")
    is_paid = models.BooleanField(default=False, db_index=True, help_text="Indica si el pedido está cobrado al 100% aunque siga en otra fase")
    
    platform = models.CharField(max_length=50, choices=PLATFORM_CHOICES, blank=True, null=True, default='', help_text="Plataforma de venta")
    shipping = models.CharField(max_length=50, choices=SHIPPING_CHOICES, blank=True, null=True, default='', help_text="Método de envío")
    
    notes = models.TextField(blank=True, null=True, help_text="Notas adicionales")
    has_vat = models.BooleanField(default=False, help_text="¿Incluye IVA (21%) en el precio total?")
    has_irpf = models.BooleanField(default=False, help_text="¿Descontar IRPF (21%) de la ganancia?")

    # Gestión de Pagos y Paga y Señal
    deposit_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Paga y señal / Adelanto cobrado (€)")
    deposit_method = models.CharField(max_length=50, choices=PAYMENT_METHOD_CHOICES, blank=True, null=True, default='', help_text="Método del adelanto")
    final_payment_method = models.CharField(max_length=50, choices=PAYMENT_METHOD_CHOICES, blank=True, null=True, default='', help_text="Método de cobro restante/final")
    payment_notes = models.CharField(max_length=255, blank=True, null=True, default='', help_text="Detalles o notas sobre los pagos")
    submission_token = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)

    def update_status_dates(self, new_status=None):
        """Actualiza automáticamente las fechas de estado si no han sido fijadas."""
        import datetime
        current = new_status or self.status
        today = datetime.date.today()
        if current == 'Enviado' and not self.shipped_date:
            self.shipped_date = today
        elif current == 'Entregado':
            if not self.delivered_date:
                self.delivered_date = today
            if not self.shipped_date:
                self.shipped_date = today
        elif current == 'Cobrado':
            self.is_paid = True
            if not self.paid_date:
                self.paid_date = today
            if not self.delivered_date:
                self.delivered_date = today
            if not self.shipped_date:
                self.shipped_date = today

    def calculate_unit_cost(self):
        """Calcula el coste unitario de producción según peso, tiempo y extras."""
        w = float(self.weight_grams or 0)
        h = float(self.print_time_hours or 0)
        m = float(self.print_time_minutes or 0)
        extra = float(self.extra_costs or 0)
        
        total_hours = h + (m / 60)
        if w > 0 and total_hours > 0:
            cost_filament = 0.02 * w
            cost_energy = 0.15 * 0.12 * total_hours
            cost_wear = 0.30 * total_hours
            cost_subtotal = cost_filament + cost_energy + cost_wear
            error_margin = cost_subtotal * 0.15
            return round(cost_subtotal + error_margin + extra, 2)
        elif self.product:
            return float(self.product.calculate_production_cost())
        return 0.0

    def save(self, *args, **kwargs):
        import decimal
        qty = decimal.Decimal(str(self.quantity or 1))
        
        if self.unit_price is not None:
            self.unit_price = decimal.Decimal(str(self.unit_price))
        if self.price is not None:
            self.price = decimal.Decimal(str(self.price))
        if self.unit_cost is not None:
            self.unit_cost = decimal.Decimal(str(self.unit_cost))
        if self.total_cost is not None:
            self.total_cost = decimal.Decimal(str(self.total_cost))
        if self.extra_costs is not None:
            self.extra_costs = decimal.Decimal(str(self.extra_costs))
        
        # Auto-completar descripción si hay producto y no hay descripción manual
        if self.product and not self.description:
            self.description = self.product.title
            
        # Si hay producto y los datos de fabricación están vacíos, rellenarlos desde el producto
        if self.product:
            if self.weight_grams is None:
                self.weight_grams = self.product.weight_grams
            if self.print_time_hours is None:
                self.print_time_hours = self.product.print_time_hours
            if self.print_time_minutes is None:
                self.print_time_minutes = self.product.print_time_minutes
            if self.extra_costs is None or self.extra_costs == 0:
                self.extra_costs = self.product.extra_costs or decimal.Decimal('0.00')

        # Auto-asignar fechas según estado
        self.update_status_dates()

        # Limpiar espacios en teléfono y sincronizar contacto, teléfono y email
        import re
        if self.client_phone:
            self.client_phone = re.sub(r'\s+', '', str(self.client_phone))
        if not self.client_contact:
            parts = [p for p in [self.client_phone, self.client_email] if p]
            if parts:
                self.client_contact = " · ".join(parts)
        elif not self.client_phone and not self.client_email and self.client_contact:
            if '@' in self.client_contact:
                self.client_email = self.client_contact
            else:
                self.client_phone = self.client_contact

        # Calcular coste unitario
        calc_u_cost = self.calculate_unit_cost()
        if calc_u_cost > 0:
            self.unit_cost = decimal.Decimal(str(calc_u_cost))
        elif self.unit_cost is None:
            self.unit_cost = decimal.Decimal('0.00')
            
        # Calcular coste total si está vacío o es 0
        if (self.total_cost is None or self.total_cost == 0) and self.unit_cost:
            self.total_cost = self.unit_cost * qty

        # Calcular precio unitario y total
        if self.unit_price is not None and self.unit_price > 0:
            if self.price is None or self.price == 0:
                self.price = self.unit_price * qty
        elif self.price is not None and self.price > 0:
            if self.unit_price is None or self.unit_price == 0:
                self.unit_price = round(self.price / qty, 2)
        elif self.product:
            product_p = self.product.sale_price if (self.product.is_on_sale and self.product.sale_price) else self.product.price
            self.unit_price = product_p
            self.price = product_p * qty
            
        # Asegurar sede por defecto (España) si no se especifica ninguna
        if not self.branch_id:
            main_b = Branch.objects.filter(is_main=True).first()
            if main_b:
                self.branch = main_b

        super().save(*args, **kwargs)
        self._clear_cached_properties()

    _CACHED_ORDER_PROPS = (
        'profit', 'all_filaments', 'are_all_items_realizado', 'is_all_completed',
        'whatsapp_phone', 'whatsapp_url', 'deadline_info', 'total_weight_calc',
        'total_print_time_hours', 'hourly_rate_info', 'total_print_time_str',
        'total_items_count', 'profit_margin_percent',
    )

    def _clear_cached_properties(self):
        for prop in self._CACHED_ORDER_PROPS:
            self.__dict__.pop(prop, None)

    @cached_property
    def hourly_rate_info(self):
        """Ratio de rentabilidad horaria de la pieza individual (€/h)."""
        h = float(self.print_time_hours or 0) + (float(self.print_time_minutes or 0) / 60.0)
        total_item_hours = h * (self.quantity or 1)
        if total_item_hours <= 0:
            return None
        try:
            p = float(self.profit)
        except Exception:
            return None
        rate = round(p / total_item_hours, 2)
        rate_str = f"{rate:.2f} €/h"
        if rate >= 3.0:
            badge_css = 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30'
            icon = '⚡'
        elif rate >= 1.40:
            badge_css = 'bg-teal-500/15 text-teal-700 dark:text-teal-300 border-teal-500/30'
            icon = '⚡'
        elif rate >= 1.00:
            badge_css = 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30'
            icon = '⏳'
        else:
            badge_css = 'bg-rose-500/15 text-rose-700 dark:text-rose-400 border-rose-500/30 font-bold'
            icon = '⚠️'
        return {
            'rate': rate,
            'rate_str': rate_str,
            'icon': icon,
            'badge_css': badge_css
        }

    @cached_property
    def profit(self):
        """Calcula la ganancia real descontando el coste de producción y el envío si lo asume el vendedor, considerando IVA e IRPF si aplican."""
        import decimal
        if self.price is not None and self.total_cost is not None:
            p = decimal.Decimal(str(self.price))
            c = decimal.Decimal(str(self.total_cost))
            
            # Si el coste de envío se incluyó en el total presupuestado, se descuenta para medir la ganancia neta de producción
            if self.include_shipping_in_total and self.shipping_cost:
                p -= decimal.Decimal(str(self.shipping_cost))
                if p < 0:
                    p = decimal.Decimal('0.00')

            # Si incluye IVA, la base imponible sobre la que se calcula la ganancia es p / 1.21
            if self.has_vat:
                base_p = p / decimal.Decimal('1.21')
            else:
                base_p = p
                
            base_profit = base_p - c
            
            # Si el envío lo paga el vendedor (ProPrint3D) y no lo cobró en el presupuesto, se descuenta del beneficio
            if self.shipping_cost and self.shipping_cost_paid_by == 'seller' and not self.include_shipping_in_total:
                base_profit -= decimal.Decimal(str(self.shipping_cost))
            
            # Si descuenta IRPF, descuenta un 21% de la ganancia total
            if self.has_irpf:
                return round(base_profit * decimal.Decimal('0.79'), 2) if base_profit > 0 else round(base_profit, 2)
            return round(base_profit, 2)
        return decimal.Decimal('0.00')

    @property
    def tracking_carrier(self):
        """Identifica el transportista de seguimiento ('inpost', 'correos' o 'other')."""
        code = (self.tracking_number or '').strip()
        if not code:
            return ''
        lower_code = code.lower()
        if lower_code.startswith(('http://', 'https://')):
            if 'inpost.' in lower_code or 'mondialrelay' in lower_code:
                return 'inpost'
            if 'correos.' in lower_code:
                return 'correos'
            return 'other'
        ship_lower = (self.shipping or '').strip().lower()
        if 'inpost' in ship_lower:
            return 'inpost'
        if 'correos' not in ship_lower and re.fullmatch(r'\d{6,15}', code):
            return 'inpost'
        return 'correos'

    @property
    def tracking_carrier_label(self):
        carrier = self.tracking_carrier
        if carrier == 'inpost':
            return 'InPost'
        if carrier == 'correos':
            return 'Correos'
        if carrier == 'other':
            return 'Envío'
        return ''

    @property
    def tracking_url(self):
        """Genera el enlace directo al localizador oficial de Correos o InPost."""
        code = (self.tracking_number or '').strip()
        if not code:
            return None
        if code.lower().startswith(('http://', 'https://')):
            return code
        if self.tracking_carrier == 'inpost':
            plat_lower = (self.platform or '').strip().lower()
            encoded = quote(code, safe='')
            if 'wallapop' in plat_lower:
                return f"https://www.inpost.es/segimiento-de-paquete/?ens=M1WALLAP34&exp={encoded}&language=ES"
            return f"https://www.inpost.es/segimiento-de-paquete/?exp={encoded}&language=ES"
        return f"https://www.correos.es/es/es/herramientas/localizador/envios/detalle?tracking-number={quote(code, safe='')}"

    @property
    def correos_tracking_url(self):
        """Alias compatible hacia atrás que devuelve el enlace oficial según transportista (Correos o InPost)."""
        return self.tracking_url

    @property
    def shipping_label_name(self):
        if self.shipping_label:
            import os
            return os.path.basename(self.shipping_label.name)
        return ''

    @property
    def shipping_label_extension(self):
        if self.shipping_label:
            import os
            _, ext = os.path.splitext(self.shipping_label.name)
            return ext.lower().replace('.', '')
        return ''

    @property
    def correos_tracking_number(self):
        return self.tracking_number or ''

    @correos_tracking_number.setter
    def correos_tracking_number(self, value):
        self.tracking_number = value

    @property
    def shipping_cost_estimated(self):
        return self.shipping_cost

    @shipping_cost_estimated.setter
    def shipping_cost_estimated(self, value):
        self.shipping_cost = value

    @property
    def formatted_shipping_address(self):
        return self.recipient_full_address

    @cached_property
    def all_filaments(self):
        """Devuelve los filamentos únicos utilizados en las piezas de este pedido ordenados por código."""
        prefetched = getattr(self, '_prefetched_objects_cache', {})
        if 'items' in prefetched:
            items = prefetched['items']
            if all('filaments' in getattr(it, '_prefetched_objects_cache', {}) for it in items):
                filaments_by_id = {}
                for it in items:
                    for fil in it._prefetched_objects_cache['filaments']:
                        filaments_by_id[fil.id] = fil
                return sorted(filaments_by_id.values(), key=lambda f: f.code)
        return Filament.objects.filter(order_items__order=self).distinct().order_by('code')

    @property
    def total_shipping_weight_grams(self):
        return self.calculated_total_weight_grams

    @property
    def shipping_weight_grams(self):
        return self.shipping_package_weight

    @shipping_weight_grams.setter
    def shipping_weight_grams(self, value):
        if value is not None:
            try:
                self.shipping_package_weight = int(round(float(value)))
            except (ValueError, TypeError):
                pass

    @property
    def recipient_full_address(self):
        """Devuelve la dirección de entrega formateada para Correos y etiquetas térmicas."""
        if self.shipping_address or self.shipping_city:
            parts = []
            if self.shipping_address:
                parts.append(self.shipping_address)
            loc = []
            if self.shipping_postal_code:
                loc.append(self.shipping_postal_code)
            if self.shipping_city:
                loc.append(self.shipping_city)
            if self.shipping_province and self.shipping_city and self.shipping_province.strip().lower() != self.shipping_city.strip().lower():
                loc.append(f"({self.shipping_province})")
            elif self.shipping_province and not self.shipping_city:
                loc.append(f"({self.shipping_province})")
            if loc:
                parts.append(" ".join(loc))
            return "\n".join(parts)
        elif self.customer and self.customer.address:
            return self.customer.full_address
        return ""

    @property
    def calculated_total_weight_grams(self):
        """Calcula el peso total estimado: suma de piezas del pedido + 100g de embalaje."""
        items_weight = 0
        for item in self.items.all():
            items_weight += (item.weight_grams or 0) * (item.quantity or 1)
        if items_weight == 0 and self.weight_grams:
            items_weight = (self.weight_grams or 0) * (self.quantity or 1)
        return int(items_weight + 100)

    @cached_property
    def are_all_items_realizado(self):
        """Devuelve True si todas las piezas del pedido están en estado 'Realizado'."""
        items = list(self.items.all())
        if not items:
            return self.status == 'Realizado'
        return all(i.status == 'Realizado' for i in items)

    @cached_property
    def is_all_completed(self):
        """Devuelve True si todas las piezas están realizadas o si el pedido ya está en fase de entrega/cobro."""
        if self.status in ['Realizado', 'Enviado', 'Entregado', 'Cobrado']:
            return True
        items = list(self.items.all())
        if not items:
            return False
        return all(i.status in ['Realizado', 'Enviado', 'Entregado', 'Cobrado'] for i in items)

    @staticmethod
    def _normalize_phone_for_whatsapp(raw_value):
        import re
        if not raw_value:
            return None
        raw = str(raw_value).strip()
        if not raw:
            return None
        # Si viene combinado (ej. "611223344 · correo@ejemplo.com"), inspeccionar partes sin '@'
        candidates = [part.strip() for part in raw.split('·') if '@' not in part]
        if not candidates:
            return None
        for cand in candidates:
            digits = re.sub(r'\D', '', cand)
            if not digits:
                continue
            if len(digits) == 9 and digits[0] in ('6', '7'):
                return f"34{digits}"
            elif len(digits) == 11 and digits.startswith('34') and digits[2] in ('6', '7'):
                return digits
            elif len(digits) == 13 and digits.startswith('0034') and digits[4] in ('6', '7'):
                return digits[2:]
            elif len(digits) >= 9:
                if cand.startswith('+'):
                    return digits
                if len(digits) == 9:
                    return f"34{digits}"
                return digits
        return None

    @cached_property
    def whatsapp_phone(self):
        """Devuelve el teléfono normalizado para WhatsApp revisando client_phone, client_contact y customer."""
        for raw in (
            self.client_phone,
            self.client_contact,
            self.customer.phone if self.customer_id and self.customer else None,
        ):
            normalized = self._normalize_phone_for_whatsapp(raw)
            if normalized:
                return normalized
        return None

    @cached_property
    def whatsapp_url(self):
        """Devuelve la URL de WhatsApp (https://wa.me/...) si hay un teléfono válido."""
        phone = self.whatsapp_phone
        return f"https://wa.me/{phone}" if phone else None

    @cached_property
    def deadline_info(self):
        """
        Calcula el estado y código de color de la fecha límite según el tiempo restante
        y la duración acumulada de impresión.
        Cuando el pedido pasa a 'Enviado', 'Entregado' o 'Cobrado', ya no se muestra la fecha límite.
        """
        import datetime
        if not self.deadline:
            return None
        
        # Si el pedido ya ha sido enviado, entregado o cobrado, ya no se muestra
        if self.status in ['Enviado', 'Entregado', 'Cobrado']:
            return None
        
        today = datetime.date.today()
        days_left = (self.deadline - today).days

        # Duración acumulada de impresión restante (descontando piezas ya hechas o completadas)
        items = list(self.items.all())
        if items:
            pending_items = [i for i in items if i.status not in ['Realizado', 'Enviado', 'Entregado', 'Cobrado']]
            total_mins = sum(((i.print_time_hours or 0.0) * 60 + (i.print_time_minutes or 0)) * i.remaining_quantity for i in pending_items)
        else:
            total_mins = ((self.print_time_hours or 0.0) * 60 + (self.print_time_minutes or 0)) * (self.quantity or 1)
        print_hours = total_mins / 60.0

        h_int = int(total_mins // 60)
        m_int = int(total_mins % 60)
        duration_str = f"{h_int}h {m_int}m" if total_mins > 0 else "0h"

        # Lógica de color según tiempo restante y horas de impresión requeridas
        # 1. Vencido: fecha límite ya superada
        if days_left < 0:
            level = 'overdue'
            color = 'red'
            icon = '🚨'
            days_abs = abs(days_left)
            text = f"Vencido hace {days_abs}d" if days_abs > 1 else "Vencido ayer"
            css = "bg-red-500/20 text-red-700 dark:text-red-400 border-red-500/40 ring-1 ring-red-500/30 animate-pulse font-bold"
            tooltip = f"¡Límite superado! Vencido hace {days_abs} días. Impresión estimada: {duration_str}"
        # 2. Crítico / Urgente: vence hoy, o queda <= 1 día, o las horas de impresión superan el tiempo disponible (asumiendo ~12h productivas/día)
        elif days_left == 0 or (print_hours > 0 and (days_left * 12) < print_hours) or days_left <= 1:
            level = 'critical'
            color = 'rose'
            icon = '🔥'
            if days_left == 0:
                text = "¡Vence hoy!"
            elif days_left == 1:
                text = "Queda 1 día"
            else:
                text = f"Quedan {days_left}d (Impr: {duration_str})"
            css = "bg-rose-500/20 text-rose-700 dark:text-rose-400 border-rose-500/40 font-bold"
            tooltip = f"¡Urgente! Margen crítico frente a {duration_str} de impresión necesaria."
        # 3. Advertencia: quedan 2 o 3 días, o el margen de impresión es moderadamente ajustado
        elif days_left <= 3 or (print_hours > 0 and (days_left * 16) < (print_hours * 1.8)):
            level = 'warning'
            color = 'amber'
            icon = '⏳'
            text = f"Quedan {days_left} días"
            css = "bg-amber-500/20 text-amber-800 dark:text-amber-300 border-amber-500/40 font-semibold"
            tooltip = f"Atención: Quedan {days_left} días para la entrega. Impresión estimada: {duration_str}"
        # 4. En plazo holgado
        else:
            level = 'safe'
            color = 'emerald'
            icon = '📅'
            text = f"Quedan {days_left} días"
            css = "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30 font-medium"
            tooltip = f"En plazo: Quedan {days_left} días. Impresión estimada: {duration_str}"

        return {
            'level': level,
            'color': color,
            'icon': icon,
            'text': text,
            'css': css,
            'tooltip': tooltip,
            'days_left': days_left,
            'duration_str': duration_str,
            'formatted_date': self.deadline.strftime('%d/%m/%Y'),
            'short_date': self.deadline.strftime('%d/%m'),
            'is_urgent': level in ['overdue', 'critical', 'warning'],
        }

    @property
    def remaining_amount(self):
        """Calcula el importe que queda por cobrar tras la paga y señal."""
        import decimal
        p = self.price or decimal.Decimal('0.00')
        d = self.deposit_amount or decimal.Decimal('0.00')
        rem = p - d
        return max(decimal.Decimal('0.00'), rem)

    @property
    def is_fully_paid(self):
        """Devuelve True si el pedido está cobrado (marcado como cobrado o en fase Cobrado)."""
        return bool(self.is_paid or self.status == 'Cobrado')

    @property
    def original_price_calc(self):
        """Calcula el precio original sumando piezas (+ IVA + envío si procede) antes de descuentos."""
        import decimal
        items = list(self.items.all())
        if not items:
            return self.price or decimal.Decimal('0.00')
        sum_pieces_p = sum((i.price or decimal.Decimal('0.00')) for i in items)
        if self.has_vat:
            total_p = round(sum_pieces_p * decimal.Decimal('1.21'), 2)
        else:
            total_p = round(sum_pieces_p, 2)
        if self.include_shipping_in_total and self.shipping_cost:
            total_p += decimal.Decimal(str(self.shipping_cost))
        return round(total_p, 2)

    @property
    def discount_info(self):
        """Devuelve metadatos del descuento aplicado si order.price es menor al precio original."""
        import decimal
        orig = self.original_price_calc
        final = self.price
        if orig is None or final is None:
            return None
        diff = round(orig - final, 2)
        if diff <= decimal.Decimal('0.01') or orig <= decimal.Decimal('0.00'):
            return None
        pct = int(round((diff / orig) * 100))
        return {
            'original_price': orig,
            'final_price': final,
            'discount_amount': diff,
            'discount_percent': pct,
        }

    @property
    def platform_badge_info(self):
        """Metadatos visuales (color e icono) según la plataforma de venta."""
        plat = (self.platform or '').strip()
        if plat == 'Directo':
            plat = 'WhatsApp'
        palette = {
            'Wallapop': {
                'label': 'Wallapop',
                'icon': '🛍️',
                'css': 'bg-cyan-100 text-cyan-800 border-cyan-300 dark:bg-cyan-900/50 dark:text-cyan-300 dark:border-cyan-700 hover:bg-cyan-200 dark:hover:bg-cyan-900/80',
            },
            'Wallapop Elyest': {
                'label': 'Wallapop Elyest',
                'icon': '✨',
                'css': 'bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-900/50 dark:text-purple-300 dark:border-purple-700 hover:bg-purple-200 dark:hover:bg-purple-900/80',
            },
            'Vinted': {
                'label': 'Vinted',
                'icon': '👗',
                'css': 'bg-teal-100 text-teal-800 border-teal-300 dark:bg-teal-900/50 dark:text-teal-300 dark:border-teal-700 hover:bg-teal-200 dark:hover:bg-teal-900/80',
            },
            'Web': {
                'label': 'Web',
                'icon': '🌐',
                'css': 'bg-indigo-100 text-indigo-800 border-indigo-300 dark:bg-indigo-900/50 dark:text-indigo-300 dark:border-indigo-700 hover:bg-indigo-200 dark:hover:bg-indigo-900/80',
            },
            'WhatsApp': {
                'label': 'WhatsApp',
                'icon': '💬',
                'css': 'bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-900/50 dark:text-emerald-300 dark:border-emerald-700 hover:bg-emerald-200 dark:hover:bg-emerald-900/80',
            },
            'Otro': {
                'label': 'Otro',
                'icon': '🏷️',
                'css': 'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-600 hover:bg-slate-200 dark:hover:bg-slate-700',
            },
        }
        if plat in palette:
            return palette[plat]
        if plat:
            return {
                'label': plat,
                'icon': '🏷️',
                'css': 'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-600 hover:bg-slate-200 dark:hover:bg-slate-700',
            }
        return {
            'label': 'Sin plataforma',
            'icon': '🏷️',
            'css': 'bg-gray-100 text-gray-500 border-dashed border-gray-300 dark:bg-gray-800/70 dark:text-gray-400 dark:border-gray-700 hover:bg-gray-200 dark:hover:bg-gray-800',
        }

    @property
    def shipping_badge_info(self):
        """Metadatos visuales (color e icono) según la empresa de envío asignada."""
        ship = (self.shipping or '').strip()
        palette = {
            'Correos': {
                'label': 'Correos',
                'icon': '📮',
                'css': 'bg-amber-100 text-amber-800 border-amber-300 dark:bg-amber-900/50 dark:text-amber-300 dark:border-amber-700 hover:bg-amber-200 dark:hover:bg-amber-900/80',
            },
            'Vinted Go': {
                'label': 'Vinted Go',
                'icon': '📦',
                'css': 'bg-teal-100 text-teal-800 border-teal-300 dark:bg-teal-900/50 dark:text-teal-300 dark:border-teal-700 hover:bg-teal-200 dark:hover:bg-teal-900/80',
            },
            'Inpost': {
                'label': 'Inpost',
                'icon': '🟠',
                'css': 'bg-orange-100 text-orange-800 border-orange-300 dark:bg-orange-900/50 dark:text-orange-300 dark:border-orange-700 hover:bg-orange-200 dark:hover:bg-orange-900/80',
            },
            'GLS': {
                'label': 'GLS',
                'icon': '🔵',
                'css': 'bg-blue-100 text-blue-800 border-blue-300 dark:bg-blue-900/50 dark:text-blue-300 dark:border-blue-700 hover:bg-blue-200 dark:hover:bg-blue-900/80',
            },
            'En mano': {
                'label': 'En mano',
                'icon': '🤝',
                'css': 'bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-900/50 dark:text-emerald-300 dark:border-emerald-700 hover:bg-emerald-200 dark:hover:bg-emerald-900/80',
            },
            'Otro': {
                'label': 'Otro',
                'icon': '📦',
                'css': 'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-600 hover:bg-slate-200 dark:hover:bg-slate-700',
            },
        }
        if ship in palette:
            return palette[ship]
        if ship:
            return {
                'label': ship,
                'icon': '🚚',
                'css': 'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-600 hover:bg-slate-200 dark:hover:bg-slate-700',
            }
        return {
            'label': 'Sin envío',
            'icon': '🚚',
            'css': 'bg-gray-100 text-gray-500 border-dashed border-gray-300 dark:bg-gray-800/70 dark:text-gray-400 dark:border-gray-700 hover:bg-gray-200 dark:hover:bg-gray-800',
        }

    @property
    def payment_summary_text(self):
        """Genera un texto resumen amigable de cómo se ha cobrado el pedido."""
        import decimal
        p = self.price or decimal.Decimal('0.00')
        d = self.deposit_amount or decimal.Decimal('0.00')
        dep_method = self.deposit_method or 'Adelanto'
        final_method = self.final_payment_method or 'Cobro'

        if d > 0 and self.is_fully_paid:
            rem = max(decimal.Decimal('0.00'), p - d)
            if rem > 0:
                return f"€{d:.2f} ({dep_method}) + €{rem:.2f} ({final_method})"
            else:
                return f"€{d:.2f} ({dep_method})"
        elif d > 0:
            rem = max(decimal.Decimal('0.00'), p - d)
            return f"Señal: €{d:.2f} ({dep_method}) · Pendiente: €{rem:.2f}"
        elif self.is_fully_paid and self.final_payment_method:
            return f"€{p:.2f} ({final_method})"
        elif self.is_fully_paid:
            return f"€{p:.2f} (Cobrado)"
        return "Pendiente de cobro"

    @cached_property
    def total_weight_calc(self):
        """Peso total acumulado de las piezas del pedido."""
        items = list(self.items.all())
        if items:
            return sum((i.weight_grams or 0.0) * (i.quantity or 1) for i in items)
        return (self.weight_grams or 0.0) * (self.quantity or 1)

    @cached_property
    def total_print_time_hours(self):
        """Horas totales de impresión acumuladas (en decimal)."""
        items = list(self.items.all())
        if items:
            mins = sum(((i.print_time_hours or 0.0) * 60 + (i.print_time_minutes or 0)) * (i.quantity or 1) for i in items)
        else:
            mins = ((self.print_time_hours or 0.0) * 60 + (self.print_time_minutes or 0)) * (self.quantity or 1)
        return round(mins / 60.0, 2)

    @cached_property
    def hourly_rate_info(self):
        """
        Ratio de Eficiencia Horaria: Beneficio neto por hora de máquina ocupada (€/h).
        Clasificación de rendimiento:
          - >= 6.00 €/h: Excelente rentabilidad (verde)
          - 3.00 - 5.99 €/h: Rentabilidad estándar / aceptable (ámbar)
          - < 3.00 €/h: Alerta de baja rentabilidad horaria (rojo)
        """
        h = self.total_print_time_hours
        if h <= 0:
            return None
        
        try:
            p = float(self.profit)
        except Exception:
            return None

        rate = p / h
        rate_rounded = round(rate, 2)
        rate_str = f"{rate_rounded:.2f} €/h"

        if rate >= 3.0:
            level = 'excellent'
            color = 'emerald'
            icon = '⚡'
            badge_css = 'bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30'
            tooltip = f"Eficiencia horaria top: genera {rate_str} de beneficio neto por hora de máquina ocupada ({self.total_print_time_str} en total)."
        elif rate >= 1.40:
            level = 'normal'
            color = 'teal'
            icon = '⚡'
            badge_css = 'bg-teal-500/15 text-teal-800 dark:text-teal-300 border-teal-500/30'
            tooltip = f"Eficiencia horaria buena y rentable: genera {rate_str} por hora (en la media habitual del taller)."
        elif rate >= 1.00:
            level = 'warning'
            color = 'amber'
            icon = '⏳'
            badge_css = 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30'
            tooltip = f"Eficiencia horaria ajustada: genera {rate_str} por hora de máquina ocupada. Margen moderado."
        else:
            level = 'low'
            color = 'red'
            icon = '⚠️'
            badge_css = 'bg-rose-500/15 text-rose-700 dark:text-rose-400 border-rose-500/30 font-bold'
            tooltip = f"¡Alerta de baja rentabilidad horaria! Solo genera {rate_str} ocupando la máquina durante {self.total_print_time_str}." 
        return {
            'rate': rate_rounded,
            'rate_str': rate_str,
            'text': rate_str,
            'level': level,
            'color': color,
            'icon': icon,
            'badge_css': badge_css,
            'tooltip': tooltip,
            'print_hours': h,
            'print_time_str': self.total_print_time_str,
        }

    @cached_property
    def total_print_time_str(self):
        """Tiempo de fabricación acumulado formateado (incluye días si >= 24h)."""
        items = list(self.items.all())
        if items:
            mins = sum(((i.print_time_hours or 0.0) * 60 + (i.print_time_minutes or 0)) * (i.quantity or 1) for i in items)
        else:
            mins = ((self.print_time_hours or 0.0) * 60 + (self.print_time_minutes or 0)) * (self.quantity or 1)
        mins = int(round(mins))
        h = int(mins // 60)
        m = int(mins % 60)
        h_str = f"{h}h {m}m" if m > 0 else f"{h}h"
        if h >= 24:
            days = h // 24
            dh = h % 24
            d_parts = [f"{days}d"]
            if dh > 0:
                d_parts.append(f"{dh}h")
            if m > 0:
                d_parts.append(f"{m}m")
            return f"{h_str} ({' '.join(d_parts)})"
        return h_str

    @cached_property
    def total_items_count(self):
        """Cantidad total de piezas / unidades en el pedido."""
        items = list(self.items.all())
        if items:
            return sum(i.quantity for i in items)
        return self.quantity or 1

    @property
    def profit_margin_percent(self):
        """Margen de beneficio comercial global en porcentaje."""
        p = self.price or 0
        if p > 0:
            return round(float(self.profit / p) * 100, 1)
        return 0.0

    def update_totals_from_items(self, preserve_price=False):
        """Recalcula los totales del pedido sumando las métricas de sus piezas.

        Si `preserve_price=True` y el pedido ya tiene un precio fijado (por ejemplo,
        un descuento aplicado en el presupuesto), conserva `self.price` sin
        sobrescribirlo al actualizar métricas o costes de piezas.
        """
        import decimal
        items = list(self.items.all())
        if not items:
            return
        
        total_qty = sum(i.quantity for i in items)
        sum_pieces_p = sum((i.price or decimal.Decimal('0.00')) for i in items)
        total_c = sum((i.total_cost or decimal.Decimal('0.00')) for i in items)
        total_w = sum((i.weight_grams or 0.0) for i in items)
        total_mins = sum(((i.print_time_hours or 0.0) * 60 + (i.print_time_minutes or 0)) for i in items)
        
        h = total_mins // 60
        m = int(total_mins % 60)
        
        # Si incluye IVA, aumenta un 21% al total del pedido
        if self.has_vat:
            total_p = round(sum_pieces_p * decimal.Decimal('1.21'), 2)
        else:
            total_p = sum_pieces_p

        # Si el cliente desea incluir los gastos de envío en el presupuesto
        if self.include_shipping_in_total and self.shipping_cost:
            total_p += decimal.Decimal(str(self.shipping_cost))

        if preserve_price and self.price is not None:
            total_p = self.price

        if len(items) == 1:
            desc = items[0].description
            prod = items[0].product
            u_price = round(total_p / total_qty, 2) if total_qty > 0 else items[0].unit_price
            u_cost = items[0].unit_cost
        else:
            desc = " + ".join(i.description for i in items[:3]) + (f" (+{len(items)-3} más)" if len(items) > 3 else "")
            prod = None
            u_price = round(total_p / total_qty, 2) if total_qty > 0 else decimal.Decimal('0.00')
            u_cost = round(total_c / total_qty, 2) if total_qty > 0 else decimal.Decimal('0.00')

        Order.objects.filter(pk=self.pk).update(
            quantity=total_qty,
            price=total_p,
            total_cost=total_c,
            weight_grams=total_w,
            print_time_hours=h,
            print_time_minutes=m,
            description=desc,
            product=prod,
            unit_price=u_price,
            unit_cost=u_cost
        )
        self.refresh_from_db()
        self._clear_cached_properties()

    def __str__(self):
        return f"Pedido #{self.id} - {self.description} ({self.client_name})"

# =====================================================================
# MODELO: OrderItem
# Propósito: Representa una pieza individual dentro de un pedido (Order).
# Permite que un pedido contenga múltiples piezas independientes con su
# propio coste, precio, peso, tiempo y estado en el flujo Kanban.
# =====================================================================
class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    description = models.CharField(max_length=250, help_text="Nombre o descripción de la pieza")
    filaments = models.ManyToManyField(Filament, blank=True, related_name='order_items', help_text="Filamentos/colores empleados en esta pieza")
    quantity = models.IntegerField(default=1, help_text="Cantidad de esta pieza")
    completed_quantity = models.PositiveIntegerField(default=0, help_text="Unidades ya fabricadas/impresas")
    
    # Métricas de fabricación individuales por unidad
    weight_grams = models.FloatField(null=True, blank=True, default=0.0, help_text="Peso en gramos (por unidad)")
    print_time_hours = models.FloatField(null=True, blank=True, default=0.0, help_text="Horas de impresión (por unidad)")
    print_time_minutes = models.IntegerField(null=True, blank=True, default=0, help_text="Minutos de impresión (por unidad)")
    extra_costs = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0.00, help_text="Costes extra (€)")
    
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0.00, help_text="Coste unitario (€)")
    total_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Coste total (€)")
    
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=0.00, help_text="Precio unitario (€)")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Precio total cobrado (€)")
    
    status = models.CharField(max_length=20, choices=Order.STATUS_CHOICES, default='Presupuestado', db_index=True)
    notes = models.TextField(blank=True, null=True, default='', help_text="Notas o especificaciones de la pieza")
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def remaining_quantity(self):
        """Cantidad de unidades pendientes de fabricar."""
        q = self.quantity or 1
        c = self.completed_quantity or 0
        return max(0, q - c)

    @property
    def remaining_print_time_hours(self):
        """Horas pendientes de impresión de esta pieza."""
        rem_qty = self.remaining_quantity
        h = float(self.print_time_hours or 0)
        m = float(self.print_time_minutes or 0)
        return round(((h * 60 + m) * rem_qty) / 60.0, 2)

    @property
    def remaining_print_time_str(self):
        """Texto formateado de horas pendientes de impresión (incluye días si >= 24h, ej. 293h 40m (12d 5h 40m))."""
        rem_qty = self.remaining_quantity
        h = float(self.print_time_hours or 0)
        m = float(self.print_time_minutes or 0)
        total_mins = int(round((h * 60 + m) * rem_qty))
        if total_mins <= 0:
            return "0h"
        
        hours = total_mins // 60
        mins = total_mins % 60
        h_str = f"{hours}h {mins}m" if mins > 0 else f"{hours}h"

        if hours >= 24:
            days = hours // 24
            dh = hours % 24
            d_parts = [f"{days}d"]
            if dh > 0:
                d_parts.append(f"{dh}h")
            if mins > 0:
                d_parts.append(f"{mins}m")
            return f"{h_str} ({' '.join(d_parts)})"
        return h_str

    @property
    def total_print_time_str(self):
        """Texto formateado de tiempo total de impresión de esta pieza (incluye días si >= 24h)."""
        qty = self.quantity or 1
        h = float(self.print_time_hours or 0)
        m = float(self.print_time_minutes or 0)
        total_mins = int(round((h * 60 + m) * qty))
        if total_mins <= 0:
            return "0h"
        
        hours = total_mins // 60
        mins = total_mins % 60
        h_str = f"{hours}h {mins}m" if mins > 0 else f"{hours}h"

        if hours >= 24:
            days = hours // 24
            dh = hours % 24
            d_parts = [f"{days}d"]
            if dh > 0:
                d_parts.append(f"{dh}h")
            if mins > 0:
                d_parts.append(f"{mins}m")
            return f"{h_str} ({' '.join(d_parts)})"
        return h_str

    @property
    def display_notes(self):
        """Devuelve las notas de la pieza o del pedido si es pieza única."""
        if self.notes and self.notes.strip():
            return self.notes.strip()
        if self.order and self.order.notes and self.order.notes.strip():
            # Si el pedido tiene notas y es la única pieza del pedido
            try:
                if len(self.order.items.all()) <= 1:
                    return self.order.notes.strip()
            except Exception:
                if self.order.items.count() <= 1:
                    return self.order.notes.strip()
        return ''

    def calculate_unit_cost(self):
        """Calcula el coste de producción por unidad según peso, tiempo y consumibles."""
        w = float(self.weight_grams or 0)
        h = float(self.print_time_hours or 0)
        m = float(self.print_time_minutes or 0)
        extra = float(self.extra_costs or 0)
        
        total_hours = h + (m / 60)
        if w > 0 and total_hours > 0:
            cost_filament = 0.02 * w
            cost_energy = 0.15 * 0.12 * total_hours
            cost_wear = 0.30 * total_hours
            cost_subtotal = cost_filament + cost_energy + cost_wear
            error_margin = cost_subtotal * 0.15
            return round(cost_subtotal + error_margin + extra, 2)
        elif self.product:
            return float(self.product.calculate_production_cost())
        return 0.0

    def save(self, *args, **kwargs):
        import decimal
        qty = decimal.Decimal(str(self.quantity or 1))
        
        if self.unit_price is not None:
            self.unit_price = decimal.Decimal(str(self.unit_price))
        if self.price is not None:
            self.price = decimal.Decimal(str(self.price))
        if self.unit_cost is not None:
            self.unit_cost = decimal.Decimal(str(self.unit_cost))
        if self.total_cost is not None:
            self.total_cost = decimal.Decimal(str(self.total_cost))
        if self.extra_costs is not None:
            self.extra_costs = decimal.Decimal(str(self.extra_costs))
            
        calc_cost = self.calculate_unit_cost()
        if calc_cost > 0:
            self.unit_cost = decimal.Decimal(str(calc_cost))
        elif self.unit_cost is None:
            self.unit_cost = decimal.Decimal('0.00')
            
        if (self.total_cost is None or self.total_cost == 0) and self.unit_cost:
            self.total_cost = self.unit_cost * qty
            
        if self.unit_price is not None and self.unit_price > 0:
            if self.price is None or self.price == 0:
                self.price = self.unit_price * qty
        elif self.price is not None and self.price > 0:
            if self.unit_price is None or self.unit_price == 0:
                self.unit_price = round(self.price / qty, 2)
                
        super().save(*args, **kwargs)
        if self.order_id:
            update_fields = kwargs.get('update_fields')
            metric_fields = {
                'order', 'quantity', 'price', 'unit_price',
                'total_cost', 'unit_cost', 'weight_grams',
                'print_time_hours', 'print_time_minutes', 'extra_costs',
            }
            if update_fields is None or bool(set(update_fields) & metric_fields):
                price_fields = {'order', 'quantity', 'price', 'unit_price'}
                preserve_price = update_fields is not None and not bool(set(update_fields) & price_fields)
                self.order.update_totals_from_items(preserve_price=preserve_price)

    @property
    def profit(self):
        """Ganancia neta generada por esta pieza."""
        import decimal
        p = decimal.Decimal(str(self.price or 0))
        c = decimal.Decimal(str(self.total_cost or 0))
        return p - c

    def __str__(self):
        return f"{self.quantity}x {self.description} (Pedido #{self.order_id})"

# =====================================================================
# MODELO: Review
# Propósito: Almacenar valoraciones y opiniones de los clientes.
# =====================================================================
class Review(models.Model):
    client_name = models.CharField(max_length=150, help_text="Nombre del cliente")
    text = models.TextField(help_text="Texto de la valoración")
    rating = models.PositiveSmallIntegerField(default=5, help_text="Puntuación (1-5 estrellas)")
    source = models.CharField(max_length=50, default='Wallapop', blank=True, help_text="Origen: Wallapop, Web, Google, etc.")
    client_details = models.CharField(max_length=100, blank=True, default='', help_text="Detalles del cliente (ej. 11 años en Wallapop)")
    time_ago = models.CharField(max_length=50, blank=True, default='', help_text="Tiempo relativo de la opinión (ej. Hace 2 meses)")
    is_active = models.BooleanField(default=True, help_text="¿Mostrar en la web pública?")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.client_name} - {self.rating} estrellas ({self.source})"

# =====================================================================
# MODELO: Cart y CartItem
# Propósito: Funcionalidad del carrito de compras para usuarios.
# =====================================================================
class Cart(models.Model):
    session_key = models.CharField(max_length=40, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def total_price(self):
        return sum(item.total_price for item in self.items.all())

    def __str__(self):
        return f"Cart {self.id} ({self.session_key})"

class CartItem(models.Model):
    cart = models.ForeignKey(Cart, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)

    @property
    def unit_price(self):
        return self.product.sale_price if (self.product.is_on_sale and self.product.sale_price) else self.product.price

    @property
    def total_price(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return f"{self.quantity}x {self.product.title}"


# =====================================================================
# MODELO: PublishedCatalog
# Propósito: Guardar catálogos PDF publicados con un enlace público fijo
# para compartir en Estados de WhatsApp, redes sociales o clientes.
# =====================================================================
class PublishedCatalog(models.Model):
    title = models.CharField(max_length=150, help_text="Nombre descriptivo del catálogo guardado")
    slug = models.SlugField(max_length=160, unique=True, blank=True)
    pdf_file = models.FileField(upload_to='published_catalogs/', blank=True, null=True)

    # Configuración guardada para poder regenerar manteniendo la misma URL pública
    category_slugs = models.TextField(blank=True, default='', help_text="Slugs de categoría separados por coma")
    include_prices = models.BooleanField(default=True)
    include_descriptions = models.BooleanField(default=False)
    custom_title = models.CharField(max_length=200, blank=True, default='')
    custom_subtitle = models.CharField(max_length=200, blank=True, default='')
    custom_slogan = models.CharField(max_length=250, blank=True, default='')
    custom_description = models.TextField(blank=True, default='')
    branch_slug = models.CharField(max_length=50, blank=True, default='')

    # Métricas
    total_products = models.PositiveIntegerField(default=0)
    file_size_bytes = models.PositiveIntegerField(default=0)
    download_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Catálogo PDF Publicado'
        verbose_name_plural = 'Catálogos PDF Publicados'
        ordering = ['-updated_at']

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.title) or 'catalogo'
            slug = base_slug
            counter = 2
            qs = PublishedCatalog.objects.all()
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            while qs.filter(slug=slug).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse('public_published_catalog_pdf', kwargs={'slug': self.slug})

    @property
    def category_list(self):
        return [s.strip() for s in (self.category_slugs or '').split(',') if s.strip()]

    def __str__(self):
        return f"{self.title} (/catalogo-pdf/{self.slug}/)"


@receiver([post_save, post_delete], sender=Category)
def _invalidate_categories_cache(sender, **kwargs):
    cache.delete('proprint3d:all_categories')


@receiver(post_save, sender=Category)
def _sync_category_products_media_privacy(sender, instance, **kwargs):
    """Cuando cambia is_private en una categoría, mueve las imágenes de sus productos."""
    for product in instance.products.all():
        product.sync_media_privacy()


@receiver(m2m_changed, sender=Product.categories.through)
def _sync_product_categories_media_privacy(sender, instance, action, reverse, pk_set, **kwargs):
    """Sincroniza la privacidad de las imágenes al añadir o quitar categorías a un producto."""
    if action not in ('post_add', 'post_remove', 'post_clear'):
        return
    if reverse:
        if pk_set:
            for product in Product.objects.filter(pk__in=pk_set):
                product.sync_media_privacy()
    else:
        instance.sync_media_privacy()


@receiver([post_save, post_delete], sender=Branch)
def _invalidate_branches_cache(sender, **kwargs):
    cache.delete('proprint3d:all_branches')
