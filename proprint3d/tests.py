from django.test import TestCase, Client
from django.contrib.auth.models import User
from decimal import Decimal
import datetime

from proprint3d.models import Customer, Order, OrderItem, Branch, UserProfile, Filament, Product, Cart, CartItem
from proprint3d.utils.correos_rates import (
    calculate_all_correos_options,
    calculate_correos_rate,
    calculate_volumetric_weight_grams,
    CARTA_CERTIFICADA_RATES,
    CARTA_ORDINARIA_RATES,
    PAQ_LIGERO_RATES,
    PAQ_ESTANDAR_RATES
)


class CorreosRatesTestCase(TestCase):
    def test_carta_certificada_tramos(self):
        """Verifica los tramos oficiales de Carta Certificada 2026."""
        # 0 a 20g (sumando tara o peso neto)
        res_20g = calculate_all_correos_options(weight_grams=20, packaging_margin_grams=0)
        cc_20g = next(opt for opt in res_20g['options'] if opt['code'] == 'Carta Certificada')
        self.assertEqual(cc_20g['price'], Decimal('5.74'))

        # 50g
        res_50g = calculate_all_correos_options(weight_grams=50, packaging_margin_grams=0)
        cc_50g = next(opt for opt in res_50g['options'] if opt['code'] == 'Carta Certificada')
        self.assertEqual(cc_50g['price'], Decimal('5.93'))

        # 100g
        res_100g = calculate_all_correos_options(weight_grams=100, packaging_margin_grams=0)
        cc_100g = next(opt for opt in res_100g['options'] if opt['code'] == 'Carta Certificada')
        self.assertEqual(cc_100g['price'], Decimal('6.53'))

        # 500g
        res_500g = calculate_all_correos_options(weight_grams=500, packaging_margin_grams=0)
        cc_500g = next(opt for opt in res_500g['options'] if opt['code'] == 'Carta Certificada')
        self.assertEqual(cc_500g['price'], Decimal('8.48'))

        # 1000g
        res_1000g = calculate_all_correos_options(weight_grams=1000, packaging_margin_grams=0)
        cc_1000g = next(opt for opt in res_1000g['options'] if opt['code'] == 'Carta Certificada')
        self.assertEqual(cc_1000g['price'], Decimal('11.68'))

        # 2000g (Límite máximo)
        res_2000g = calculate_all_correos_options(weight_grams=2000, packaging_margin_grams=0)
        cc_2000g = next(opt for opt in res_2000g['options'] if opt['code'] == 'Carta Certificada')
        self.assertEqual(cc_2000g['price'], Decimal('12.23'))
        self.assertTrue(cc_2000g['is_available'])

        # Supera 2000g -> no disponible para Carta Certificada
        res_2500g = calculate_all_correos_options(weight_grams=2500, packaging_margin_grams=0)
        cc_2500g = next(opt for opt in res_2500g['options'] if opt['code'] == 'Carta Certificada')
        self.assertFalse(cc_2500g['is_available'])

    def test_carta_ordinaria_tramos(self):
        """Verifica los tramos oficiales 2026 de Carta Ordinaria (sin seguimiento / no certificada)."""
        expected = [
            (20, Decimal('0.96')),
            (50, Decimal('1.15')),
            (100, Decimal('1.75')),
            (500, Decimal('3.70')),
            (1000, Decimal('6.90')),
            (2000, Decimal('7.45')),
        ]
        for weight_g, price_eur in expected:
            res = calculate_all_correos_options(weight_grams=weight_g, packaging_margin_grams=0)
            co = next(opt for opt in res['options'] if opt['service_key'] == 'carta_ordinaria')
            self.assertTrue(co['is_available'])
            self.assertEqual(co['price'], price_eur)

        self.assertEqual(calculate_correos_rate('carta_ordinaria', 0), Decimal('1.75'))
        self.assertEqual(calculate_correos_rate('carta_sin_seguimiento', 220), Decimal('3.70'))

        res_2500g = calculate_all_correos_options(weight_grams=2500, packaging_margin_grams=0)
        co_2500g = next(opt for opt in res_2500g['options'] if opt['service_key'] == 'carta_ordinaria')
        self.assertFalse(co_2500g['is_available'])

    def test_default_recommendation_and_packaging_tare(self):
        """Comprueba que por defecto se recomienda Carta Certificada sumando 100g de tara."""
        # Pieza de 220g + 100g tara = 320g -> Título <= 500g -> 8.48€
        analysis = calculate_all_correos_options(weight_grams=220, packaging_margin_grams=100)
        self.assertEqual(analysis['real_weight_grams'], 320)
        self.assertIsNotNone(analysis['recommended'])
        self.assertEqual(analysis['recommended']['code'], 'Carta Certificada')
        self.assertEqual(analysis['recommended']['price'], Decimal('8.48'))

    def test_volumetric_weight_calculation(self):
        """Verifica la fórmula oficial (L x A x H) / 6000."""
        # 30 x 20 x 10 cm = 6000 cm3 / 6000 = 1 kg = 1000 gramos
        vol_g = calculate_volumetric_weight_grams(30, 20, 10)
        self.assertEqual(vol_g, 1000)

        # Si el volumen es mayor que el peso real en paquetería estándar, se factura por volumen
        analysis = calculate_all_correos_options(
            weight_grams=200, # 200g real + 100g tara = 300g
            packaging_margin_grams=100,
            dimensions_cm=(30, 30, 20) # 18.000 / 6000 = 3 kg volumétrico (3000g)
        )
        self.assertEqual(analysis['volumetric_weight_grams'], 3000)
        self.assertEqual(analysis['billable_weight_grams'], 3000)


class CustomerAndOrderShippingTestCase(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(username='admin', password='password123', is_staff=True)
        self.client = Client()
        self.client.login(username='admin', password='password123')

    def test_customer_creation_and_order_linking(self):
        """Crea un cliente habitual y verifica su vinculación al pedido."""
        cust = Customer.objects.create(
            name="Marta García",
            phone="612345678",
            email="marta@example.com",
            address="C/ Marina 45, 2º 1ª",
            postal_code="08005",
            city="Barcelona",
            province="Barcelona"
        )
        self.assertEqual(cust.full_address, "C/ Marina 45, 2º 1ª\n08005 Barcelona")

        order = Order.objects.create(
            customer=cust,
            client_name=cust.name,
            client_contact=cust.phone,
            order_date=datetime.date.today(),
            shipping_address=cust.address,
            shipping_postal_code=cust.postal_code,
            shipping_city=cust.city,
            shipping_province=cust.province,
            correos_service="carta_certificada",
            tracking_number="PK123456789ES",
            price=Decimal('50.00'),
            total_cost=Decimal('15.00'),
            shipping_cost=Decimal('8.48'),
            shipping_cost_paid_by='seller' # El taller asume el envío
        )

        OrderItem.objects.create(
            order=order,
            description="Lámpara Voronoi",
            quantity=1,
            weight_grams=220.0,
            unit_cost=Decimal('15.00'),
            total_cost=Decimal('15.00'),
            unit_price=Decimal('50.00'),
            price=Decimal('50.00')
        )

        # Ganancia: 50.00 - 15.00 - 8.48 (envío) = 26.52€
        self.assertEqual(order.profit, Decimal('26.52'))

        # Tracking URL
        self.assertIn("PK123456789ES", order.correos_tracking_url)

        # Peso total estimado: 220g + 100g tara = 320g
        self.assertEqual(order.calculated_total_weight_grams, 320)

    def test_thermal_label_view(self):
        """Verifica que la plantilla de etiqueta térmica de 58mm se renderiza correctamente."""
        order = Order.objects.create(
            client_name="Carlos Ruiz",
            client_contact="677889900",
            order_date=datetime.date.today(),
            shipping_address="Av. Diagonal 200",
            shipping_postal_code="08018",
            shipping_city="Barcelona",
            shipping_province="Barcelona",
            correos_service="carta_certificada",
            tracking_number="CD987654321ES",
            price=Decimal('25.00')
        )
        OrderItem.objects.create(
            order=order,
            description="Pieza Soporte",
            quantity=1,
            weight_grams=150.0,
            price=Decimal('25.00')
        )

        response = self.client.get(f'/crm/order/{order.id}/thermal-label/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')

        # Verificar datos del remitente fijo
        self.assertIn("Eleazar Hernández", content)
        self.assertIn("C/ Empordá 136", content)
        self.assertIn("08186", content)

        # Verificar QR
        self.assertIn("proprint3d.shop", content)

        # Verificar destinatario
        self.assertIn("Carlos Ruiz", content)
        self.assertIn("Av. Diagonal 200", content)
        self.assertIn("08018", content)

        # Verificar que el teléfono NO aparece en la etiqueta (privacidad acordada)
        self.assertNotIn("677889900", content)

        # Verificar línea de corte y datos internos al final
        self.assertIn("CORTAR ANTES DE PEGAR", content)
        self.assertIn(f"Pedido:</strong> #{order.id}", content)
        self.assertIn("Peso est.:</strong> 250g", content) # 150g pieza + 100g caja

    def test_api_shipping_calculate_exact_tare(self):
        """Verifica que la API sume exactamente 100g de tara una sola vez (220g + 100g = 320g)."""
        response = self.client.get('/crm/api/shipping/calculate/?weight_grams=220&add_tare=1')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        analysis = data['shipping_analysis']
        # El peso total debe ser 320g (no 420g)
        self.assertEqual(analysis['real_weight_grams'], 320)
        # La opción recomendada es Carta Certificada a 8.48€
        self.assertEqual(analysis['recommended']['code'], 'Carta Certificada')
        self.assertEqual(analysis['recommended']['price'], '8.48')

    def test_client_phone_and_email_fields(self):
        """Verifica que el teléfono y el email se almacenen por separado y sincronicen el contacto."""
        order = Order.objects.create(
            client_name="Laura Pons",
            client_phone="655443322",
            client_email="laura@example.com",
            order_date=datetime.date.today(),
            price=Decimal('20.00'),
            total_cost=Decimal('5.00')
        )
        self.assertEqual(order.client_phone, "655443322")
        self.assertEqual(order.client_email, "laura@example.com")
        self.assertIn("655443322", order.client_contact)
        self.assertIn("laura@example.com", order.client_contact)

    def test_include_shipping_in_total_and_profit(self):
        """Verifica que si include_shipping_in_total=True, el envío se sume al presupuesto y la ganancia se mantenga neta."""
        order = Order.objects.create(
            client_name="Pere Valls",
            order_date=datetime.date.today(),
            shipping_cost=Decimal('6.53'),
            shipping_cost_paid_by='client',
            include_shipping_in_total=True
        )
        OrderItem.objects.create(
            order=order,
            description="Llavero 3D",
            quantity=2,
            unit_cost=Decimal('2.00'),
            total_cost=Decimal('4.00'),
            unit_price=Decimal('10.00'),
            price=Decimal('20.00')
        )
        order.update_totals_from_items()
        # Total cobrado al cliente = 20.00 (piezas) + 6.53 (envío) = 26.53€
        self.assertEqual(order.price, Decimal('26.53'))
        # Beneficio neto del taller = 20.00 (piezas) - 4.00 (coste) = 16.00€
        self.assertEqual(order.profit, Decimal('16.00'))

    def test_api_postal_code_lookup(self):
        """Comprueba el endpoint de autocompletado de provincia por código postal."""
        response = self.client.get('/crm/api/postal-code/08186/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['postal_code'], '08186')
        self.assertEqual(data['province'], 'Barcelona')

    def test_about_view_renders_reviews(self):
        """Verifica que la vista 'quienes-somos' cargue las reviews activas."""
        from proprint3d.models import Review
        Review.objects.create(client_name="Test User", text="Excelente calidad", rating=5, is_active=True)
        response = self.client.get('/quienes-somos/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test User")
        self.assertContains(response, "Excelente calidad")

    def test_reviews_auto_seed_when_empty(self):
        """Verifica que si no hay reviews en la base de datos, get_verified_reviews siembra automáticamente."""
        from proprint3d.models import Review
        from proprint3d.utils.reviews_seed import get_verified_reviews
        Review.objects.all().delete()
        self.assertEqual(Review.objects.count(), 0)
        reviews = get_verified_reviews(limit=10)
        self.assertGreaterEqual(len(reviews), 5)
        self.assertEqual(Review.objects.count(), 9)

    def test_catalog_pdf_generation_view(self):
        """Verifica la generación del PDF del catálogo para staff."""
        from proprint3d.models import Category, Product
        cat = Category.objects.create(name="Navidad", slug="navidad")
        Product.objects.create(title="Árbol 3D", price=Decimal('15.00'), is_active=True)
        
        # Como admin logueado con opciones personalizadas
        response = self.client.get('/crm/catalogo-pdf/?categories=navidad&include_prices=0&include_descriptions=1&custom_title=Edicion+Especial')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('Catalogo_ProPrint3D_Edicion_Especial_', response['Content-Disposition'])

        # Como usuario no autenticado -> redirige al login
        anon_client = Client()
        anon_res = anon_client.get('/crm/catalogo-pdf/navidad/')
        self.assertEqual(anon_res.status_code, 302)
        self.assertIn('/login/', anon_res['Location'])

    def test_order_quote_pdf_with_shipping(self):
        """Verifica que el PDF del presupuesto de pedido incluya el envío tras el subtotal."""
        order = Order.objects.create(
            client_name="Enrique Puig",
            client_contact="660112233",
            order_date=datetime.date.today(),
            shipping="Correos",
            correos_service="carta_certificada",
            tracking_number="CD0C8E0000199330028907K",
            shipping_cost=Decimal('5.50'),
            include_shipping_in_total=True,
            unit_price=Decimal('20.00'),
            price=Decimal('25.50')
        )
        self.assertIn("tracking-number=CD0C8E0000199330028907K", order.correos_tracking_url)

        response = self.client.get(f'/crm/order/{order.id}/quote-pdf/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('Presupuesto_Enrique_Puig_', response['Content-Disposition'])

        # Comprobar que en el HTML renderizado aparezca el número de tracking, link y web
        from django.template.loader import render_to_string
        from proprint3d.views import get_quote_logo_base64

        logo_b64 = get_quote_logo_base64()
        self.assertTrue(logo_b64.startswith("data:image/png;base64,"))

        html = render_to_string('quote_pdf.html', {
            'logo_b64': logo_b64,
            'quote': {
                'id': order.id,
                'client_name': order.client_name,
                'client_contact': order.client_contact,
                'subtotal': '20.00',
                'shipping_cost': '5.50',
                'shipping_title': 'Envío certificado',
                'tracking_number': order.tracking_number,
                'tracking_url': order.correos_tracking_url,
                'total_price': '25.50',
                'items': [],
            }
        })
        self.assertIn("CD0C8E0000199330028907K", html)
        self.assertIn("Envío certificado", html)
        self.assertIn(order.correos_tracking_url, html)
        self.assertIn("www.proprint3d.shop", html)

        # Verificar que el número de seguimiento NO está en Datos del Cliente
        client_section = html.split('<div class="client-section">')[1].split('</div>')[0]
        self.assertNotIn(order.tracking_number, client_section)

    def test_order_quote_pdf_without_shipping_in_total(self):
        """Verifica que si include_shipping_in_total=False, el envío NO aparezca en el presupuesto ni se sume al total."""
        from unittest.mock import patch
        from django.template.loader import render_to_string

        order = Order.objects.create(
            client_name="Maria Gomez",
            client_contact="660998877",
            order_date=datetime.date.today(),
            shipping="Correos",
            correos_service="carta_certificada",
            tracking_number="CD0C8E0000199330028999X",
            shipping_cost=Decimal('5.50'),
            include_shipping_in_total=False,
            unit_price=Decimal('20.00'),
            price=Decimal('20.00')
        )
        with patch('proprint3d.views.render_to_string', wraps=render_to_string) as mock_render:
            response = self.client.get(f'/crm/order/{order.id}/quote-pdf/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Content-Type'], 'application/pdf')
            self.assertIn('Presupuesto_Maria_Gomez_', response['Content-Disposition'])

            # Verificar el contexto pasado a la plantilla
            context = mock_render.call_args[0][1]
            quote = context['quote']
            self.assertIsNone(quote['shipping_cost'])
            self.assertIsNone(quote['shipping_title'])
            self.assertEqual(quote['total_price'], '20.00')
            self.assertFalse(quote['include_shipping_in_total'])

            # Verificar el HTML generado
            rendered_html = render_to_string('quote_pdf.html', context)
            self.assertNotIn('5.50', rendered_html)
            self.assertNotIn('Envío certificado', rendered_html)
            self.assertNotIn('Incluido', rendered_html)


class BranchMultiSiteTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.branch_espana, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={
                'name': 'España',
                'whatsapp': '34621042622',
                'phone': '+34 621 04 26 22',
                'greeting_name': 'ProPrint3D',
                'is_main': True,
                'is_active': True,
            }
        )
        self.branch_canarias, _ = Branch.objects.get_or_create(
            slug='canarias',
            defaults={
                'name': 'Canarias',
                'whatsapp': '34697868621',
                'phone': '+34 697 86 86 21',
                'greeting_name': 'ProPrint3D Canarias',
                'city': 'Santa Cruz de Tenerife',
                'is_main': False,
                'is_active': True,
            }
        )
        self.branch_canarias.city = 'Santa Cruz de Tenerife'
        self.branch_canarias.save()
        self.superadmin = User.objects.create_superuser('superadmin', 'admin@example.com', 'password123')
        self.canarias_user = User.objects.create_user('canarias_admin', 'canarias@example.com', 'password123', is_staff=True)
        self.canarias_user.profile.branch = self.branch_canarias
        self.canarias_user.profile.save()

        # Crear pedidos de prueba
        self.order_esp = Order.objects.create(
            branch=self.branch_espana,
            client_name="Cliente Península",
            order_date=datetime.date.today(),
            price=Decimal('25.00')
        )
        self.order_can = Order.objects.create(
            branch=self.branch_canarias,
            client_name="Cliente Tenerife",
            order_date=datetime.date.today(),
            price=Decimal('40.00')
        )

    def test_switch_branch_view(self):
        """Verifica que cambiar de sede guarde la elección en la sesión."""
        response = self.client.get('/cambiar-sede/canarias/', follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session.get('branch_slug'), 'canarias')

    def test_branch_context_processor(self):
        """Verifica que el context processor inyecte el WhatsApp correcto."""
        # Sin seleccionar: defecto España
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['current_whatsapp'], '34621042622')

        # Con cambio a Canarias
        self.client.get('/cambiar-sede/canarias/')
        response = self.client.get('/')
        self.assertEqual(response.context['current_whatsapp'], '34697868621')
        self.assertTrue(response.context['is_canarias'])

    def test_crm_branch_isolation(self):
        """El administrador de Canarias solo ve los pedidos de Canarias en el CRM."""
        self.client.force_login(self.canarias_user)
        response = self.client.get('/crm/')
        self.assertEqual(response.status_code, 200)
        # Debe ver Cliente Tenerife pero NO Cliente Península
        self.assertContains(response, "Cliente Tenerife")
        self.assertNotContains(response, "Cliente Península")

    def test_crm_superadmin_defaults_to_espana(self):
        """El superadmin entra por defecto a la vista de España (Península)."""
        self.client.force_login(self.superadmin)
        response = self.client.get('/crm/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['selected_branch_slug'], 'espana')
        self.assertContains(response, "Cliente Península")
        self.assertNotContains(response, "Cliente Tenerife")

        # Al elegir 'all', ve ambos con distintivo
        response_all = self.client.get('/crm/?branch=all')
        self.assertTrue(response_all.context['is_all_branches_view'])
        self.assertContains(response_all, "Cliente Península")
        self.assertContains(response_all, "Cliente Tenerife")

    def test_catalog_pdf_canarias_data(self):
        """Verifica que el catálogo generado para Canarias use el teléfono y dirección de Santa Cruz de Tenerife."""
        from proprint3d.utils.catalog_pdf import build_catalog_context
        ctx_canarias = build_catalog_context(branch=self.branch_canarias)
        self.assertEqual(ctx_canarias['whatsapp_display'], '697 868 621')
        self.assertEqual(ctx_canarias['location'], 'Santa Cruz de Tenerife')

        ctx_espana = build_catalog_context(branch=self.branch_espana)
        self.assertEqual(ctx_espana['whatsapp_display'], '621 042 622')
        self.assertIn('Barcelona', ctx_espana['location'])

    def test_crm_superadmin_creates_order_in_canarias(self):
        """Verifica que el superadmin en el CRM de Canarias cree el pedido en Canarias y se refleje allí."""
        self.client.force_login(self.superadmin)
        
        # 1. Visitar CRM Canarias
        crm_can = self.client.get('/crm/?branch=canarias')
        self.assertEqual(crm_can.status_code, 200)
        self.assertEqual(crm_can.context['selected_branch_slug'], 'canarias')

        # 2. Abrir formulario de nuevo pedido
        new_order_page = self.client.get('/crm/order/new/?branch=canarias')
        self.assertEqual(new_order_page.status_code, 200)
        self.assertEqual(new_order_page.context['target_branch'].slug, 'canarias')

        # 3. Crear pedido con sede Canarias
        import json
        post_data = {
            'client_name': 'Cliente Canarias Especial',
            'client_phone': '699112233',
            'client_email': 'canarias@especial.es',
            'order_date': str(datetime.date.today()),
            'status': 'Presupuestado',
            'branch_slug': 'canarias',
            'pieces_json': json.dumps([{
                'description': 'Llavero Canarias',
                'quantity': 3,
                'weight_grams': 25,
                'print_time_hours': 1,
                'print_time_minutes': 0,
                'unit_price': 10.0,
                'price': 30.0,
            }]),
            'save_as_customer': 'true',
        }
        resp = self.client.post('/crm/order/new/', post_data)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('branch=canarias', resp.url)

        # 4. Verificar que el pedido existe y pertenece a Canarias
        order = Order.objects.filter(client_name='Cliente Canarias Especial').first()
        self.assertIsNotNone(order)
        self.assertEqual(order.branch, self.branch_canarias)

        # 5. Comprobar que aparece en CRM Canarias y NO en España
        crm_canarias = self.client.get('/crm/?branch=canarias')
        self.assertContains(crm_canarias, "Cliente Canarias Especial")

        crm_espana = self.client.get('/crm/?branch=espana')
        self.assertNotContains(crm_espana, "Cliente Canarias Especial")

    def test_api_customers_search_live_filtering(self):
        """Verifica que el buscador de clientes en agenda filtre en vivo por nombre y teléfono respetando la sede."""
        self.client.force_login(self.superadmin)
        Customer.objects.create(
            name="Laura Sanchez",
            phone="+34 654 32 10 98",
            email="laura@test.es",
            city="Las Palmas",
            postal_code="35001",
            branch=self.branch_canarias
        )

        # Búsqueda por nombre en Canarias
        res_name = self.client.get('/crm/api/customers/search/?q=Laura&branch=canarias')
        self.assertEqual(res_name.status_code, 200)
        data_name = res_name.json()
        self.assertTrue(data_name['success'])
        self.assertTrue(any(c['name'] == 'Laura Sanchez' for c in data_name['customers']))

        # Búsqueda por dígitos de teléfono en Canarias
        res_phone = self.client.get('/crm/api/customers/search/?q=654321&branch=canarias')
        self.assertEqual(res_phone.status_code, 200)
        data_phone = res_phone.json()
        self.assertTrue(data_phone['success'])
        self.assertTrue(any(c['name'] == 'Laura Sanchez' for c in data_phone['customers']))

        # En España NO debe aparecer el cliente de Canarias (ni por nombre ni por teléfono)
        res_esp = self.client.get('/crm/api/customers/search/?q=Laura&branch=espana')
        self.assertFalse(any(c['name'] == 'Laura Sanchez' for c in res_esp.json()['customers']))
        res_esp_phone = self.client.get('/crm/api/customers/search/?q=654321&branch=espana')
        self.assertFalse(any(c['name'] == 'Laura Sanchez' for c in res_esp_phone.json()['customers']))

    def test_crm_customers_isolated_between_espana_and_canarias(self):
        """España y Canarias mantienen listas de clientes completamente separadas en vistas, API y guardado."""
        import json

        cust_esp = Customer.objects.create(
            name="Cliente Compartido",
            phone="600111222",
            city="Barcelona",
            branch=self.branch_espana,
        )
        cust_can = Customer.objects.create(
            name="Cliente Exclusivo Canarias",
            phone="699333444",
            city="La Laguna",
            branch=self.branch_canarias,
        )

        # 1. Contexto de crm_dashboard y order_create aislado por sede
        self.client.force_login(self.superadmin)
        crm_esp = self.client.get('/crm/?branch=espana')
        esp_cust_ids = {c.id for c in crm_esp.context['customers']}
        self.assertIn(cust_esp.id, esp_cust_ids)
        self.assertNotIn(cust_can.id, esp_cust_ids)

        crm_can = self.client.get('/crm/?branch=canarias')
        can_cust_ids = {c.id for c in crm_can.context['customers']}
        self.assertIn(cust_can.id, can_cust_ids)
        self.assertNotIn(cust_esp.id, can_cust_ids)

        new_order_can = self.client.get('/crm/order/new/?branch=canarias')
        new_can_ids = {c.id for c in new_order_can.context['customers']}
        self.assertIn(cust_can.id, new_can_ids)
        self.assertNotIn(cust_esp.id, new_can_ids)

        # 2. Guardar cliente con el mismo nombre desde pedido en Canarias crea un registro independiente en Canarias
        post_data = {
            'client_name': 'Cliente Compartido',
            'client_phone': '699000111',
            'order_date': str(datetime.date.today()),
            'status': 'Presupuestado',
            'branch_slug': 'canarias',
            'pieces_json': json.dumps([{
                'description': 'Pieza Tenerife',
                'quantity': 1,
                'unit_price': 15.0,
                'price': 15.0,
            }]),
            'save_as_customer': 'true',
        }
        resp_create = self.client.post('/crm/order/new/', post_data)
        self.assertEqual(resp_create.status_code, 302)

        same_name_customers = Customer.objects.filter(name='Cliente Compartido')
        self.assertEqual(same_name_customers.count(), 2)
        self.assertTrue(same_name_customers.filter(branch=self.branch_espana, phone='600111222').exists())
        self.assertTrue(same_name_customers.filter(branch=self.branch_canarias, phone='699000111').exists())

        # 3. Editar pedido de Canarias con save_as_customer crea/actualiza cliente en Canarias, no en España
        resp_edit = self.client.post(
            f'/crm/api/order/{self.order_can.id}/edit/',
            data=json.dumps({
                'client_name': 'Nuevo Cliente Editado Canarias',
                'client_phone': '688777666',
                'save_as_customer': True,
                'order_date': str(datetime.date.today()),
                'pieces': [{
                    'description': 'Pieza Editada',
                    'quantity': 1,
                    'unit_price': 20.0,
                    'price': 20.0,
                }],
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_edit.status_code, 200)
        self.assertTrue(resp_edit.json()['success'])
        edited_cust = Customer.objects.filter(name='Nuevo Cliente Editado Canarias').first()
        self.assertIsNotNone(edited_cust)
        self.assertEqual(edited_cust.branch, self.branch_canarias)

        # 4. Usuario admin de Canarias solo ve/busca/guarda clientes de Canarias aunque pida otra sede
        self.client.force_login(self.canarias_user)
        search_attempt = self.client.get('/crm/api/customers/search/?q=Cliente&branch=espana')
        self.assertEqual(search_attempt.status_code, 200)
        returned_names = [c['name'] for c in search_attempt.json()['customers']]
        self.assertIn('Cliente Exclusivo Canarias', returned_names)
        self.assertNotIn('Barcelona', [c['city'] for c in search_attempt.json()['customers']])

        save_new = self.client.post(
            '/crm/api/customers/save/',
            data=json.dumps({'name': 'Directo Canarias API', 'city': 'Adeje'}),
            content_type='application/json',
        )
        self.assertEqual(save_new.status_code, 200)
        self.assertEqual(save_new.json()['customer']['branch_slug'], 'canarias')

        forbidden_edit = self.client.post(
            '/crm/api/customers/save/',
            data=json.dumps({'id': cust_esp.id, 'name': 'Hack España'}),
            content_type='application/json',
        )
        self.assertEqual(forbidden_edit.status_code, 403)

    def test_order_quote_pdf_canarias_branch_data(self):
        """Verifica que el presupuesto en PDF para un pedido de Canarias muestre la sede, teléfono y ubicación de Canarias."""
        self.client.force_login(self.superadmin)
        order = Order.objects.create(
            branch=self.branch_canarias,
            client_name="Cliente Tenerife Presupuesto",
            client_phone="697868621",
            client_contact="697868621",
            order_date=datetime.date.today(),
            price=Decimal('75.00'),
            status='Presupuestado'
        )
        OrderItem.objects.create(
            order=order,
            description="Pieza 3D Canarias",
            quantity=1,
            unit_price=Decimal('75.00'),
            price=Decimal('75.00')
        )

        resp = self.client.get(f'/crm/order/{order.id}/quote-pdf/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertTrue(len(resp.content) > 1000)

        # Verificar renderizado de plantilla
        from django.template.loader import render_to_string
        from proprint3d.views import get_quote_logo_base64
        quote_data = {
            'id': order.id,
            'client_name': order.client_name,
            'client_contact': order.client_contact,
            'created_at': order.order_date,
            'items': [{'custom_title': 'Pieza 3D Canarias', 'quantity': 1, 'unit_price': '75.00', 'calculated_cost': '75.00'}],
            'subtotal': '75.00',
            'total_price': '75.00',
            'branch': self.branch_canarias,
        }
        html = render_to_string('quote_pdf.html', {
            'quote': quote_data,
            'order': order,
            'quote_branch': self.branch_canarias,
            'logo_b64': get_quote_logo_base64(),
        })
        self.assertIn("ProPrint3D", html)
        self.assertNotIn("SEDE CANARIAS", html)
        self.assertIn("Santa Cruz de Tenerife", html)
        self.assertIn("697 868 621", html)


class FilamentManagementTestCase(TestCase):
    def setUp(self):
        self.branch_espana, _ = Branch.objects.get_or_create(
            slug="espana",
            defaults={"name": "Sede Península", "is_main": True}
        )
        self.branch_canarias, _ = Branch.objects.get_or_create(
            slug="canarias",
            defaults={"name": "Sede Canarias", "is_main": False}
        )
        self.user = User.objects.create_superuser(username="admin_filamentos", password="password123")
        self.client = Client()
        self.client.force_login(self.user)

    def test_filament_creation_and_branch_scoping(self):
        """Verifica la creación con código y unicidad por sede."""
        from django.db import IntegrityError

        fil_es = Filament.objects.create(
            branch=self.branch_espana,
            code=4,
            brand="eSun",
            material="PLA+",
            color_name="Gris Espacial",
            color_hex="#808080",
            spools_closed=2,
            spools_opened=1,
            min_closed_alert=1
        )
        self.assertEqual(fil_es.display_name, "#4 eSun PLA+ Gris Espacial")
        self.assertFalse(fil_es.is_low_stock)

        # Mismo código en Canarias es válido porque está en otra sede
        fil_can = Filament.objects.create(
            branch=self.branch_canarias,
            code=4,
            brand="Elegoo",
            material="PETG",
            color_name="Negro",
            color_hex="#000000"
        )
        self.assertEqual(fil_can.branch.slug, "canarias")

        # Mismo código en la misma sede España debe fallar por unique_together
        with self.assertRaises(IntegrityError):
            Filament.objects.create(
                branch=self.branch_espana,
                code=4,
                brand="Sunlu",
                material="PLA",
                color_name="Blanco"
            )

    def test_filament_stock_adjust_api(self):
        """Prueba la API de ajuste rápido de bobinas y apertura de bobinas."""
        import json

        fil = Filament.objects.create(
            branch=self.branch_espana,
            code=7,
            brand="Bambu Lab",
            material="PLA Basic",
            color_name="Verde Menta",
            color_hex="#00FF99",
            spools_closed=3,
            spools_opened=1,
            min_closed_alert=2
        )

        # 1. Abrir bobina: resta 1 a cerradas y suma 1 a abiertas
        res_open = self.client.post(
            "/crm/filamentos/api/adjust-stock/",
            data=json.dumps({"filament_id": fil.id, "action": "open_spool"}),
            content_type="application/json"
        )
        self.assertEqual(res_open.status_code, 200)
        data = res_open.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["spools_closed"], 2)
        self.assertEqual(data["spools_opened"], 2)

        # 2. Restar 1 a cerradas: ahora queda 1 cerrada (<= min_closed_alert=2 => is_low_stock True)
        res_dec = self.client.post(
            "/crm/filamentos/api/adjust-stock/",
            data=json.dumps({"filament_id": fil.id, "action": "dec_closed"}),
            content_type="application/json"
        )
        self.assertEqual(res_dec.status_code, 200)
        data_dec = res_dec.json()
        self.assertEqual(data_dec["spools_closed"], 1)
        self.assertTrue(data_dec["is_low_stock"])

    def test_order_item_filament_association_and_all_filaments(self):
        """Verifica la asignación de filamentos a piezas y la propiedad agregada order.all_filaments."""
        fil1 = Filament.objects.create(branch=self.branch_espana, code=1, brand="eSun", material="PLA", color_name="Negro")
        fil2 = Filament.objects.create(branch=self.branch_espana, code=2, brand="eSun", material="PLA", color_name="Blanco")

        order = Order.objects.create(
            branch=self.branch_espana,
            client_name="Cliente Filamentos",
            status="Presupuestado",
            order_date=datetime.date.today()
        )

        item1 = OrderItem.objects.create(order=order, description="Pieza Bicolor", quantity=1)
        item1.filaments.add(fil1, fil2)

        item2 = OrderItem.objects.create(order=order, description="Pieza Monocolor", quantity=2)
        item2.filaments.add(fil1)

        # Consolida sin duplicar: debe tener fil1 y fil2
        all_fils = order.all_filaments
        self.assertEqual(len(all_fils), 2)
        fil_codes = {f.code for f in all_fils}
        self.assertEqual(fil_codes, {1, 2})

    def test_order_edit_api_saves_filaments(self):
        """Verifica que el endpoint de edición de pedidos guarde los filament_ids de cada pieza."""
        import json

        fil4 = Filament.objects.create(branch=self.branch_espana, code=4, brand="eSun", material="PLA", color_name="Gris")
        order = Order.objects.create(
            branch=self.branch_espana,
            client_name="Cliente API Edit",
            status="Presupuestado",
            order_date=datetime.date.today()
        )
        item = OrderItem.objects.create(order=order, description="Soporte Auriculares", quantity=1)

        payload = {
            "client_name": "Cliente API Edit",
            "order_date": str(datetime.date.today()),
            "status": "En proceso",
            "pieces": [
                {
                    "id": item.id,
                    "description": "Soporte Auriculares Modificado",
                    "quantity": 1,
                    "filament_ids": [fil4.id]
                }
            ]
        }

        res = self.client.post(
            f"/crm/api/order/{order.id}/edit/",
            data=json.dumps(payload),
            content_type="application/json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json().get("success"))

        item.refresh_from_db()
        self.assertEqual(item.filaments.count(), 1)
        self.assertEqual(item.filaments.first().code, 4)


class SitemapTestCase(TestCase):
    def test_sitemap_xml_accessible_and_no_noindex(self):
        resp = self.client.get('/sitemap.xml')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('application/xml', resp['Content-Type'])
        self.assertNotIn('X-Robots-Tag', resp.headers)
        self.assertIn('<urlset', resp.content.decode('utf-8'))


class CartAjaxTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.product = Product.objects.create(
            title="Soporte Auriculares 3D",
            slug="soporte-auriculares-3d",
            description="Soporte resistente impreso en PLA.",
            price=Decimal('15.50'),
            is_active=True
        )

    def test_add_to_cart_standard_redirect(self):
        resp = self.client.post(f"/cart/add/{self.product.id}/")
        self.assertEqual(resp.status_code, 302)
        cart = Cart.objects.first()
        self.assertIsNotNone(cart)
        self.assertEqual(cart.items.count(), 1)
        self.assertEqual(cart.items.first().quantity, 1)

    def test_add_to_cart_ajax_json_response(self):
        resp = self.client.post(
            f"/cart/add/{self.product.id}/",
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get('success'))
        self.assertEqual(data.get('cart_item_count'), 1)
        self.assertEqual(data.get('cart_total'), '15.50')
        self.assertEqual(data['product']['title'], 'Soporte Auriculares 3D')
        self.assertEqual(data['product']['quantity'], 1)


class WhatsAppCatalogFeedTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.product1 = Product.objects.create(
            title="Llavero Copa Mundial",
            slug="llavero-copa-mundial",
            description="Llavero impreso en 3D color dorado.",
            price=Decimal('7.50'),
            is_active=True
        )
        self.product_hidden = Product.objects.create(
            title="Pieza Oculta Prototipo",
            slug="pieza-oculta-prototipo",
            description="No debe aparecer en el catálogo público.",
            price=Decimal('20.00'),
            is_active=False
        )

    def test_whatsapp_catalog_feed_csv(self):
        resp = self.client.get('/catalog/whatsapp-catalog.csv')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('text/csv', resp['Content-Type'])
        content = resp.content.decode('utf-8-sig')
        # Verificar cabecera requerida por Meta
        self.assertIn('id,title,description,availability,condition,price,sale_price,link,image_link,brand', content)
        # Producto activo debe estar
        self.assertIn(f"PROPRINT-{self.product1.id}", content)
        self.assertIn("Llavero Copa Mundial", content)
        self.assertIn("7.50 EUR", content)
        self.assertIn("in stock", content)
        # Producto oculto no debe estar
        self.assertNotIn("Pieza Oculta Prototipo", content)

    def test_whatsapp_catalog_download_param(self):
        resp = self.client.get('/catalog/whatsapp-catalog.csv?download=1')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('attachment', resp['Content-Disposition'])


class CrmKanbanProductLinkTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username="crm_staff",
            password="testpassword123",
            is_staff=True,
            is_superuser=True,
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug="espana",
            defaults={
                "name": "España",
                "is_main": True,
                "is_active": True,
            },
        )
        self.catalog_product = Product.objects.create(
            title="Trofeo Copa 3D",
            slug="trofeo-copa-3d",
            description="Trofeo personalizado impreso en 3D.",
            price=Decimal('25.00'),
            is_active=True,
        )

    def test_kanban_catalog_product_cards_are_clickable(self):
        order_active = Order.objects.create(
            branch=self.branch,
            client_name="Cliente Prueba",
            order_date=datetime.date.today(),
            status="En proceso",
            price=Decimal('40.00'),
        )
        OrderItem.objects.create(
            order=order_active,
            product=self.catalog_product,
            description="Trofeo Copa 3D",
            quantity=1,
            price=Decimal('25.00'),
            status="En proceso",
        )
        OrderItem.objects.create(
            order=order_active,
            product=None,
            description="Pieza A Medida Unica",
            quantity=1,
            price=Decimal('15.00'),
            status="En proceso",
        )

        order_shipped = Order.objects.create(
            branch=self.branch,
            client_name="Cliente Enviado",
            order_date=datetime.date.today(),
            status="Enviado",
            price=Decimal('25.00'),
        )
        OrderItem.objects.create(
            order=order_shipped,
            product=self.catalog_product,
            description="Trofeo Copa 3D",
            quantity=2,
            price=Decimal('25.00'),
            status="Enviado",
        )

        self.client.force_login(self.staff_user)
        resp = self.client.get('/crm/')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')

        product_url = f"/product/{self.catalog_product.slug}/"
        self.assertIn(f'href="{product_url}"', html)
        self.assertIn(f"openKanbanPieceProduct(event, '{product_url}')", html)
        self.assertIn(f'data-product-url="{product_url}"', html)
        self.assertIn("Pieza A Medida Unica", html)

        # La tarjeta de producto de catálogo aparece en vista full (En proceso + Enviado)
        # y en vista compacta (Enviado), mientras la pieza a medida no recibe enlace
        self.assertEqual(html.count(f"openKanbanPieceProduct(event, '{product_url}')"), 2)

        detail_resp = self.client.get(product_url)
        self.assertEqual(detail_resp.status_code, 200)


class CatalogPdfWhatsAppMessageTestCase(TestCase):
    def test_catalog_pdf_whatsapp_message_includes_product_web_url(self):
        import urllib.parse
        from proprint3d.models import Category
        from proprint3d.utils.catalog_pdf import build_catalog_context

        branch, _ = Branch.objects.get_or_create(
            slug="espana",
            defaults={
                "name": "España",
                "whatsapp": "34621042622",
                "greeting_name": "ProPrint3D",
                "is_main": True,
                "is_active": True,
            },
        )
        cat = Category.objects.create(name="Llaveros", slug="llaveros")
        prod_cat = Product.objects.create(
            title="Llavero Copa Mundial",
            slug="llavero-copa-mundial",
            price=Decimal('7.50'),
            is_active=True,
        )
        prod_cat.categories.add(cat)

        prod_orphan = Product.objects.create(
            title="Soporte Especial",
            slug="soporte-especial",
            price=Decimal('12.00'),
            is_active=True,
        )

        ctx = build_catalog_context(branch=branch)
        all_products = [p for page in ctx['pages'] for p in page['products']]
        by_id = {p['id']: p for p in all_products}

        cat_decoded = urllib.parse.unquote(by_id[prod_cat.id]['wa_url'])
        self.assertIn(
            "Hola ProPrint3D, me interesa la pieza 'Llavero Copa Mundial' del catálogo de Llaveros.\n\nhttps://proprint3d.shop/product/llavero-copa-mundial/",
            cat_decoded,
        )

        orphan_decoded = urllib.parse.unquote(by_id[prod_orphan.id]['wa_url'])
        self.assertIn(
            "Hola ProPrint3D, me interesa la pieza 'Soporte Especial' del catálogo.\n\nhttps://proprint3d.shop/product/soporte-especial/",
            orphan_decoded,
        )


class ProductPackTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.staff_user = User.objects.create_user(
            username="pack_admin",
            password="testpassword123",
            is_staff=True,
            is_superuser=True,
        )
        self.base_product = Product.objects.create(
            title="Llavero Base",
            slug="llavero-base",
            description="Llavero individual del catálogo.",
            price=Decimal('10.00'),
            weight_grams=15.0,
            print_time_hours=0.0,
            print_time_minutes=45,
            extra_costs=Decimal('0.50'),
            is_active=True,
        )

    def test_admin_dashboard_renders_pack_builder_and_subtle_metrics(self):
        self.client.force_login(self.staff_user)
        resp = self.client.get('/dashboard/')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('id="pack-builder-section"', html)
        self.assertIn('id="pack-discount-bar"', html)
        self.assertIn('id="pack-disc-btn-10"', html)
        self.assertIn('class="pack-disc-total"', html)
        self.assertIn('id="product-margin-badge"', html)
        self.assertIn('id="kpi-product-hourly"', html)
        self.assertIn('Llavero Base', html)

    def test_create_mixed_pack_with_catalog_and_custom_pieces(self):
        import json
        from proprint3d.models import ProductPackItem

        self.client.force_login(self.staff_user)
        pack_items = [
            {
                'product_id': self.base_product.id,
                'title': 'Llavero Base',
                'quantity': 2,
                'weight_grams': 15.0,
                'print_time_hours': 0,
                'print_time_minutes': 45,
                'extra_costs': 0.50,
            },
            {
                'product_id': None,
                'title': 'Caja Personalizada Sin Catálogo',
                'quantity': 1,
                'weight_grams': 35.0,
                'print_time_hours': 1,
                'print_time_minutes': 20,
                'extra_costs': 1.50,
            },
        ]
        resp = self.client.post('/dashboard/', {
            'save_product': '1',
            'title': 'Pack Mixto Especial',
            'is_pack': 'on',
            'description': 'Pack con producto de catálogo y pieza exclusiva.',
            'price': '24.90',
            'is_active': 'on',
            'pack_items_json': json.dumps(pack_items),
        })
        self.assertEqual(resp.status_code, 302)

        pack = Product.objects.filter(title='Pack Mixto Especial').first()
        self.assertIsNotNone(pack)
        self.assertTrue(pack.is_pack)
        self.assertEqual(pack.pack_items.count(), 2)
        # Peso agregado: 2*15 + 1*35 = 65g; Tiempo: 2*45m + 80m = 170m = 2h 50m; Extras: 2*0.50 + 1.50 = 2.50
        self.assertEqual(pack.weight_grams, 65.0)
        self.assertEqual(pack.print_time_hours, 2.0)
        self.assertEqual(pack.print_time_minutes, 50)
        self.assertEqual(pack.extra_costs, Decimal('2.50'))
        self.assertIsNone(pack.pack_savings)

        # Catálogo muestra badge Pack
        cat_resp = self.client.get('/')
        self.assertEqual(cat_resp.status_code, 200)
        self.assertContains(cat_resp, '📦 Pack')

        # Detalle muestra ambas piezas (la del catálogo con enlace, la otra sin enlace)
        detail_resp = self.client.get(f'/product/{pack.slug}/')
        self.assertEqual(detail_resp.status_code, 200)
        detail_html = detail_resp.content.decode('utf-8')
        self.assertIn('Este pack incluye', detail_html)
        self.assertIn(f'href="/product/{self.base_product.slug}/"', detail_html)
        self.assertIn('Caja Personalizada Sin Catálogo', detail_html)
        self.assertNotIn('Ahorras', detail_html)

    def test_edit_pack_to_all_catalog_shows_savings(self):
        import json

        pack = Product.objects.create(
            title='Pack Catálogo Puro',
            slug='pack-catalogo-puro',
            description='Pack de prueba.',
            price=Decimal('15.00'),
            is_pack=True,
            is_active=True,
        )
        self.client.force_login(self.staff_user)
        resp = self.client.post(f'/product/{pack.slug}/edit/', {
            'title': 'Pack Catálogo Puro',
            'is_pack': 'on',
            'description': 'Dos llaveros con descuento.',
            'price': '15.00',
            'is_active': 'on',
            'pack_items_json': json.dumps([{
                'product_id': self.base_product.id,
                'title': 'Llavero Base',
                'quantity': 2,
                'weight_grams': 15.0,
                'print_time_hours': 0,
                'print_time_minutes': 45,
                'extra_costs': 0.50,
            }]),
        })
        self.assertEqual(resp.status_code, 302)
        pack.refresh_from_db()
        self.assertEqual(pack.pack_individual_total, Decimal('20.00'))
        self.assertEqual(pack.pack_savings, Decimal('5.00'))

        detail_resp = self.client.get(f'/product/{pack.slug}/')
        self.assertContains(detail_resp, 'Ahorras €5,00')

    def test_pack_empty_description_autogenerates_and_pdf_shows_pack_badge(self):
        import json
        from django.template.loader import render_to_string
        from proprint3d.utils.catalog_pdf import build_catalog_context

        self.client.force_login(self.staff_user)
        resp = self.client.post('/dashboard/', {
            'save_product': '1',
            'title': 'Pack Sin Descripcion Manual',
            'is_pack': 'on',
            'description': '',
            'price': '18.00',
            'is_active': 'on',
            'pack_items_json': json.dumps([
                {
                    'product_id': self.base_product.id,
                    'title': 'Llavero Base',
                    'quantity': 2,
                },
                {
                    'product_id': None,
                    'title': 'Soporte Extra',
                    'quantity': 1,
                    'weight_grams': 20,
                    'print_time_hours': 1,
                    'print_time_minutes': 0,
                },
            ]),
        })
        self.assertEqual(resp.status_code, 302)
        pack = Product.objects.get(title='Pack Sin Descripcion Manual')
        self.assertIn('Incluye:', pack.description)
        self.assertIn('- 2x Llavero Base', pack.description)
        self.assertIn('- 1x Soporte Extra', pack.description)

        ctx = build_catalog_context()
        html = render_to_string('catalog_pdf.html', ctx)
        self.assertIn('<span class="pack-badge">PACK</span>', html)


class CatalogLiveSearchTestCase(TestCase):
    def setUp(self):
        from proprint3d.models import Category

        self.staff_user = User.objects.create_user(
            username='staff_search', password='password123', is_staff=True
        )
        self.cat_gaming = Category.objects.create(name='Gaming', slug='gaming')
        self.cat_hogar = Category.objects.create(name='Hogar', slug='hogar')

        self.prod_title_match = Product.objects.create(
            title='Soporte para Mando PS5',
            slug='soporte-mando-ps5',
            description='Base elegante para escritorio.',
            price=Decimal('14.90'),
            is_on_sale=True,
            sale_price=Decimal('11.90'),
            is_active=True,
        )
        self.prod_title_match.categories.add(self.cat_gaming)

        self.prod_desc_match = Product.objects.create(
            title='Organizador Modular',
            slug='organizador-modular',
            description='Ideal junto al soporte de escritorio y cables.',
            price=Decimal('9.50'),
            is_active=True,
        )
        self.prod_desc_match.categories.add(self.cat_hogar)

        self.prod_hidden = Product.objects.create(
            title='Soporte Secreto Taller',
            slug='soporte-secreto-taller',
            description='Solo visible para administradores.',
            price=Decimal('25.00'),
            is_active=False,
        )
        self.prod_hidden.categories.add(self.cat_gaming)

    def test_catalog_renders_live_search_elements(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="catalog-search-form"')
        self.assertContains(resp, 'id="catalog-search-dropdown"')
        self.assertContains(resp, 'id="catalog-results-container"')
        self.assertContains(resp, '/api/catalog/search/')

    def test_live_search_ranks_title_before_description_and_hides_inactive(self):
        resp = self.client.get('/api/catalog/search/?q=soporte')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual(data['query'], 'soporte')
        self.assertEqual(data['total_count'], 2)
        titles = [item['title'] for item in data['suggestions']]
        self.assertEqual(titles, ['Soporte para Mando PS5', 'Organizador Modular'])
        self.assertNotIn('Soporte Secreto Taller', titles)
        self.assertTrue(data['suggestions'][0]['is_on_sale'])
        self.assertEqual(data['suggestions'][0]['sale_price'], '11.90')
        self.assertIn('Soporte para Mando PS5', data['grid_html'])
        self.assertNotIn('Soporte Secreto Taller', data['grid_html'])

    def test_live_search_multi_term_and_category_filter(self):
        resp = self.client.get('/api/catalog/search/?q=soporte+mando&category=gaming')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['total_count'], 1)
        self.assertEqual(data['suggestions'][0]['slug'], 'soporte-mando-ps5')
        self.assertIn('category=gaming', data['suggestions'][0]['url'])

        resp_ofertas = self.client.get('/api/catalog/search/?q=soporte&category=ofertas')
        self.assertEqual(resp_ofertas.status_code, 200)
        self.assertEqual(resp_ofertas.json()['total_count'], 1)

    def test_live_search_ocultos_requires_staff(self):
        anon_resp = self.client.get('/api/catalog/search/?q=soporte&category=ocultos')
        self.assertEqual(anon_resp.status_code, 200)
        anon_data = anon_resp.json()
        anon_slugs = [item['slug'] for item in anon_data['suggestions']]
        self.assertNotIn('soporte-secreto-taller', anon_slugs)
        self.assertNotIn('Soporte Secreto Taller', anon_data['grid_html'])

        self.client.force_login(self.staff_user)
        staff_resp = self.client.get('/api/catalog/search/?q=soporte&category=ocultos')
        self.assertEqual(staff_resp.status_code, 200)
        staff_data = staff_resp.json()
        self.assertEqual(staff_data['total_count'], 1)
        self.assertEqual(staff_data['suggestions'][0]['slug'], 'soporte-secreto-taller')

    def test_live_search_empty_query_restores_all_active(self):
        resp = self.client.get('/api/catalog/search/?q=')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['suggestions'], [])
        self.assertEqual(data['total_count'], 2)
        self.assertIn('Organizador Modular', data['grid_html'])


class CatalogPdfCacheAndJobTestCase(TestCase):
    def setUp(self):
        from proprint3d.models import Category

        self.staff_user = User.objects.create_user(
            username='staff_pdf', password='password123', is_staff=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug="espana",
            defaults={
                "name": "España",
                "whatsapp": "34621042622",
                "phone": "+34 621 04 26 22",
                "is_main": True,
                "is_active": True,
            },
        )
        self.category = Category.objects.create(name="Hogar", slug="hogar")
        self.product = Product.objects.create(
            title="Maceta Geométrica",
            slug="maceta-geometrica",
            description="Maceta impresa en 3D.",
            price=Decimal('12.50'),
            is_active=True,
        )
        self.product.categories.add(self.category)

    def test_disk_cache_reuse_and_invalidation_on_product_change(self):
        import tempfile
        from unittest.mock import patch
        from django.test import override_settings
        from proprint3d.utils.catalog_pdf import (
            compute_catalog_cache_key,
            generate_catalog_pdf_to_cache,
            get_cached_catalog_pdf,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            with override_settings(MEDIA_ROOT=tmp_dir):
                first = generate_catalog_pdf_to_cache(
                    category_slugs=['hogar'],
                    branch=self.branch,
                )
                self.assertTrue(first['pdf_path'].endswith('.pdf'))
                self.assertGreater(first['size_bytes'], 0)

                cached = get_cached_catalog_pdf(first['cache_key'])
                self.assertIsNotNone(cached)
                self.assertEqual(cached['filename'], first['filename'])

                # La segunda llamada debe reutilizar la caché en disco sin invocar WeasyPrint
                with patch('proprint3d.utils.catalog_pdf.weasyprint.HTML') as mocked_html:
                    second = generate_catalog_pdf_to_cache(
                        category_slugs=['hogar'],
                        branch=self.branch,
                    )
                    mocked_html.assert_not_called()
                    self.assertEqual(second['cache_key'], first['cache_key'])

                # Al editar un producto, la huella cambia e invalida la clave automáticamente
                self.product.price = Decimal('14.00')
                self.product.save()
                new_key = compute_catalog_cache_key(
                    category_slugs=['hogar'],
                    branch=self.branch,
                )
                self.assertNotEqual(new_key, first['cache_key'])

    def test_prepare_status_and_stream_endpoints_and_management_command(self):
        import json
        import os
        import tempfile
        from django.core.management import call_command
        from django.test import override_settings
        from proprint3d.utils.catalog_pdf import compute_catalog_cache_key

        self.client.force_login(self.staff_user)

        with tempfile.TemporaryDirectory() as tmp_dir:
            with override_settings(MEDIA_ROOT=tmp_dir):
                cache_key = compute_catalog_cache_key(
                    category_slugs=['hogar'],
                    include_prices=True,
                    include_descriptions=False,
                    branch=self.branch,
                )
                job_file = os.path.join(tmp_dir, 'job.json')
                with open(job_file, 'w', encoding='utf-8') as f:
                    json.dump({
                        'cache_key': cache_key,
                        'category_slugs': ['hogar'],
                        'include_prices': True,
                        'include_descriptions': False,
                        'branch_slug': 'espana',
                        'force': False,
                        'media_root': tmp_dir,
                    }, f)

                call_command('generate_catalog_pdf_job', job_file=job_file)

                # prepare debe detectar que ya está en caché en disco y responder 'ready' al instante
                prep_resp = self.client.get('/crm/catalogo-pdf/prepare/?categories=hogar&branch=espana')
                self.assertEqual(prep_resp.status_code, 200)
                prep_data = prep_resp.json()
                self.assertEqual(prep_data['status'], 'ready')
                self.assertTrue(prep_data['cached'])
                self.assertEqual(prep_data['cache_key'], cache_key)

                # status debe confirmar 'ready' y progreso al 100%
                st_resp = self.client.get(f'/crm/catalogo-pdf/status/?key={cache_key}&preview=1')
                self.assertEqual(st_resp.status_code, 200)
                st_data = st_resp.json()
                self.assertEqual(st_data['status'], 'ready')
                self.assertEqual(st_data['progress'], 100)
                self.assertIn(f'cache_key={cache_key}', st_data['download_url'])

                # clave inválida -> 400
                bad_resp = self.client.get('/crm/catalogo-pdf/status/?key=invalid!')
                self.assertEqual(bad_resp.status_code, 400)

                # descarga streaming desde disco
                dl_resp = self.client.get(st_data['download_url'])
                self.assertEqual(dl_resp.status_code, 200)
                self.assertEqual(dl_resp['Content-Type'], 'application/pdf')
                body = b''.join(dl_resp.streaming_content)
                dl_resp.close()
                self.assertTrue(body.startswith(b'%PDF-'))

    def test_publish_list_public_download_refresh_and_delete_catalog(self):
        import json
        import os
        import tempfile
        from django.test import override_settings
        from proprint3d.models import PublishedCatalog
        from proprint3d.utils.catalog_pdf import generate_catalog_pdf_to_cache

        with tempfile.TemporaryDirectory() as tmp_dir:
            with override_settings(MEDIA_ROOT=tmp_dir):
                cached = generate_catalog_pdf_to_cache(
                    category_slugs=['hogar'],
                    include_prices=True,
                    include_descriptions=False,
                    branch=self.branch,
                )

                # Sin login no se puede publicar ni listar guardados
                anon_client = Client()
                self.assertEqual(anon_client.get('/crm/catalogo-pdf/published/').status_code, 302)

                # Publicar como staff
                self.client.force_login(self.staff_user)
                pub_resp = self.client.post(
                    '/crm/catalogo-pdf/publish/',
                    data=json.dumps({
                        'cache_key': cached['cache_key'],
                        'title': 'Hogar Verano',
                        'category_slugs': ['hogar'],
                        'include_prices': True,
                        'include_descriptions': False,
                        'branch_slug': 'espana',
                    }),
                    content_type='application/json',
                )
                self.assertEqual(pub_resp.status_code, 200)
                pub_data = pub_resp.json()
                self.assertTrue(pub_data['success'])
                slug = pub_data['catalog']['slug']
                self.assertEqual(slug, 'hogar-verano')

                # Listado admin incluye el catálogo guardado
                list_resp = self.client.get('/crm/catalogo-pdf/published/')
                self.assertEqual(list_resp.status_code, 200)
                self.assertEqual(len(list_resp.json()['catalogs']), 1)

                # El enlace público funciona SIN login y fuerza descarga (attachment) para compartir desde WhatsApp
                public_resp = anon_client.get(f'/catalogo-pdf/{slug}/')
                self.assertEqual(public_resp.status_code, 200)
                self.assertEqual(public_resp['Content-Type'], 'application/pdf')
                self.assertIn('attachment;', public_resp['Content-Disposition'])
                pdf_body = b''.join(public_resp.streaming_content)
                public_resp.close()
                self.assertTrue(pdf_body.startswith(b'%PDF-'))

                published = PublishedCatalog.objects.get(slug=slug)
                self.assertEqual(published.download_count, 1)
                saved_file_path = published.pdf_file.path
                self.assertTrue(os.path.exists(saved_file_path))

                # ?preview=1 abre inline y no suma descarga
                preview_resp = anon_client.get(f'/catalogo-pdf/{slug}/?preview=1')
                self.assertEqual(preview_resp.status_code, 200)
                self.assertIn('inline;', preview_resp['Content-Disposition'])
                preview_resp.close()
                published.refresh_from_db()
                self.assertEqual(published.download_count, 1)

                # Actualizar (publish_id) mantiene el slug y contador
                upd_resp = self.client.post(
                    '/crm/catalogo-pdf/publish/',
                    data=json.dumps({
                        'cache_key': cached['cache_key'],
                        'publish_id': published.id,
                    }),
                    content_type='application/json',
                )
                self.assertEqual(upd_resp.status_code, 200)
                published.refresh_from_db()
                self.assertEqual(published.slug, 'hogar-verano')
                self.assertEqual(published.download_count, 1)

                # Eliminar limpia BD y disco
                del_resp = self.client.post(f'/crm/catalogo-pdf/published/{published.id}/delete/')
                self.assertEqual(del_resp.status_code, 200)
                self.assertFalse(PublishedCatalog.objects.filter(pk=published.id).exists())
                self.assertFalse(os.path.exists(published.pdf_file.path))


class CrmThemeAndOverlayRegressionTestCase(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username='staff_ui', password='password123', is_staff=True
        )
        self.client.force_login(self.staff_user)

    def test_crm_renders_light_mode_inputs_and_non_blocking_cart_toast(self):
        resp = self.client.get('/crm/')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')

        # El toast del carrito oculto no debe tener pointer-events-auto ni estar visible sin hidden
        self.assertIn('id="cart-toast" \n         class="hidden fixed', html)
        self.assertIn('id="cart-toast-card" class="pointer-events-none', html)

        # El color-scheme se sincroniza en base.html
        self.assertIn('color-scheme: light;', html)
        self.assertIn('id="crm-dashboard-root"', html)
        self.assertIn('syncResponsiveKanbanLayout', html)

    def test_quote_builder_and_forms_do_not_force_dark_inputs_in_light_mode(self):
        from proprint3d.forms import QuoteForm, CalculatorForm

        quote_html = str(QuoteForm()['client_name'])
        calc_html = str(CalculatorForm()['weight_grams'])
        self.assertIn('bg-white dark:bg-gray-800', quote_html)
        self.assertIn('bg-white dark:bg-gray-800', calc_html)

        resp = self.client.get('/quotes/build/')
        self.assertEqual(resp.status_code, 200)
        page_html = resp.content.decode('utf-8')
        self.assertNotIn('bg-gray-800 text-white border-gray-600', page_html)

    def test_crm_active_only_filter_shows_unpaid_orders_from_all_dates(self):
        branch, _ = Branch.objects.get_or_create(
            slug="espana",
            defaults={"name": "España", "is_main": True, "is_active": True},
        )
        old_active = Order.objects.create(
            branch=branch,
            client_name="Cliente Antiguo Activo",
            order_date=datetime.date(2024, 3, 15),
            status="En proceso",
            price=Decimal('30.00'),
        )
        OrderItem.objects.create(
            order=old_active,
            description="Pieza 2024",
            quantity=1,
            price=Decimal('30.00'),
            status="En proceso",
        )
        recent_active = Order.objects.create(
            branch=branch,
            client_name="Cliente Reciente Activo",
            order_date=datetime.date(2026, 12, 1),
            status="Presupuestado",
            price=Decimal('20.00'),
        )
        OrderItem.objects.create(
            order=recent_active,
            description="Pieza 2026",
            quantity=1,
            price=Decimal('20.00'),
            status="Presupuestado",
        )
        paid_order = Order.objects.create(
            branch=branch,
            client_name="Cliente Ya Cobrado",
            order_date=datetime.date(2026, 12, 2),
            status="Cobrado",
            price=Decimal('50.00'),
        )
        OrderItem.objects.create(
            order=paid_order,
            description="Pieza Cobrada",
            quantity=1,
            price=Decimal('50.00'),
            status="Cobrado",
        )

        # Con active_only=1 aunque vengan parámetros de fecha antiguos debe mostrar ambos activos de todas las fechas y ocultar Cobrado
        resp = self.client.get('/crm/?active_only=1&year_from=2026&month_from=12')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn("Cliente Antiguo Activo", html)
        self.assertIn("Cliente Reciente Activo", html)
        self.assertNotIn("Cliente Ya Cobrado", html)
        self.assertNotIn('data-status="Cobrado"', html)
        self.assertIn('id="btn-toggle-active-only"', html)

    def test_carta_ordinaria_ui_api_and_quote_title(self):
        """Verifica la opción Carta Ordinaria sin seguimiento en formularios, API, etiqueta térmica y presupuesto PDF."""
        from unittest.mock import patch
        from django.template.loader import render_to_string as real_render_to_string

        crm_resp = self.client.get('/crm/')
        self.assertEqual(crm_resp.status_code, 200)
        self.assertIn('value="carta_ordinaria"', crm_resp.content.decode('utf-8'))

        new_order_resp = self.client.get('/crm/order/new/')
        self.assertEqual(new_order_resp.status_code, 200)
        self.assertIn('value="carta_ordinaria"', new_order_resp.content.decode('utf-8'))

        calc_resp = self.client.get('/crm/api/shipping/calculate/?weight_grams=220&add_tare=1')
        self.assertEqual(calc_resp.status_code, 200)
        options = calc_resp.json()['shipping_analysis']['options']
        ordinaria_opt = next(opt for opt in options if opt['service_key'] == 'carta_ordinaria')
        self.assertEqual(ordinaria_opt['price'], '3.70')

        order = Order.objects.create(
            client_name="Cliente Carta Ordinaria",
            order_date=datetime.date.today(),
            shipping="Correos",
            correos_service="carta_ordinaria",
            shipping_cost=Decimal('3.70'),
            include_shipping_in_total=True,
            price=Decimal('15.00'),
        )
        OrderItem.objects.create(
            order=order,
            description="Pieza ligera",
            quantity=1,
            price=Decimal('11.30'),
        )
        label_resp = self.client.get(f'/crm/order/{order.id}/thermal-label/')
        self.assertEqual(label_resp.status_code, 200)
        self.assertIn("Carta Ordinaria - Sin seguimiento (Correos)", label_resp.content.decode('utf-8'))

        captured_contexts = []
        def capture_render(template_name, context=None, *args, **kwargs):
            captured_contexts.append((template_name, context))
            return real_render_to_string(template_name, context, *args, **kwargs)

        with patch('proprint3d.views.render_to_string', side_effect=capture_render):
            quote_resp = self.client.get(f'/crm/order/{order.id}/quote-pdf/')
        self.assertEqual(quote_resp.status_code, 200)
        quote_ctx = next(ctx for tpl, ctx in captured_contexts if tpl == 'quote_pdf.html')
        self.assertEqual(quote_ctx['quote']['shipping_title'], "Envío ordinario (sin seguimiento)")


class Phase1PerformanceSearchAndIdempotencyTestCase(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='phase1_staff', password='password123', is_staff=True, is_superuser=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={'name': 'España', 'is_main': True, 'is_active': True},
        )
        self.client.force_login(self.staff)

    def test_order_create_idempotency_prevents_duplicate_on_double_submit(self):
        import json
        get_resp = self.client.get('/crm/order/new/')
        self.assertEqual(get_resp.status_code, 200)
        token = get_resp.context['submission_token']
        self.assertTrue(token)
        html = get_resp.content.decode('utf-8')
        self.assertIn(f'name="submission_token" value="{token}"', html)
        self.assertIn('ProPrintSearch', html)

        post_data = {
            'submission_token': token,
            'client_name': 'Cliente Doble Clic',
            'order_date': str(datetime.date.today()),
            'status': 'Presupuestado',
            'branch_slug': 'espana',
            'pieces_json': json.dumps([{
                'description': 'Soporte de mando de Playstation',
                'quantity': 2,
                'weight_grams': 50,
                'print_time_hours': 2,
                'print_time_minutes': 0,
                'unit_price': 12.0,
                'price': 24.0,
            }]),
        }
        resp1 = self.client.post('/crm/order/new/', post_data)
        resp2 = self.client.post('/crm/order/new/', post_data)
        self.assertEqual(resp1.status_code, 302)
        self.assertEqual(resp2.status_code, 302)
        self.assertEqual(Order.objects.filter(client_name='Cliente Doble Clic').count(), 1)

    def test_crm_multiword_search_and_bounded_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        fil = Filament.objects.create(
            branch=self.branch,
            code=99,
            brand='Bambu',
            material='PLA',
            color_name='Negro',
            color_hex='#111111',
            spools_closed=2,
            spools_opened=1,
        )
        prod = Product.objects.create(
            title='Soporte de mando de Playstation',
            description='Soporte gamer',
            price=Decimal('15.00'),
            is_active=True,
        )
        for idx in range(10):
            o = Order.objects.create(
                branch=self.branch,
                client_name=f'Cliente CRM {idx}',
                order_date=datetime.date.today(),
                status='En proceso',
                price=Decimal('15.00'),
            )
            it = OrderItem.objects.create(
                order=o,
                product=prod,
                description='Soporte de mando de Playstation',
                quantity=1,
                price=Decimal('15.00'),
                status='En proceso',
            )
            it.filaments.add(fil)

        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get('/crm/')
        self.assertEqual(resp.status_code, 200)
        # Antes habría hecho ~40+ queries por N+1 en 10 pedidos; ahora debe mantenerse acotado (<25)
        self.assertLess(len(ctx.captured_queries), 25)
        html = resp.content.decode('utf-8')
        self.assertIn('id="all-orders-data-json"', html)
        self.assertNotIn('const ordersPaymentData =', html)

        # Búsqueda multi-palabra no contigua en CRM ("soporte play")
        search_resp = self.client.get('/crm/?q=soporte+play')
        self.assertEqual(search_resp.status_code, 200)
        self.assertContains(search_resp, 'Cliente CRM 0')


class Phase2ZoomPackIndicatorAndWhatsAppTestCase(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='phase2_staff', password='password123', is_staff=True, is_superuser=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={'name': 'España', 'is_main': True, 'is_active': True},
        )

    def test_product_detail_shows_parent_packs_respecting_visibility(self):
        from .models import ProductPackItem
        piece = Product.objects.create(
            title='Base Soporte Individual',
            description='Base individual',
            price=Decimal('10.00'),
            is_active=True,
        )
        active_pack = Product.objects.create(
            title='Pack Gamer Completo',
            description='Pack activo',
            price=Decimal('25.00'),
            is_pack=True,
            is_active=True,
        )
        hidden_pack = Product.objects.create(
            title='Pack Borrador Oculto',
            description='Pack oculto',
            price=Decimal('30.00'),
            is_pack=True,
            is_active=False,
        )
        ProductPackItem.objects.create(pack=active_pack, product=piece, title=piece.title, quantity=2)
        ProductPackItem.objects.create(pack=hidden_pack, product=piece, title=piece.title, quantity=1)

        # Cliente público: ve el pack activo pero NO el oculto
        guest_resp = self.client.get(f'/product/{piece.slug}/')
        self.assertEqual(guest_resp.status_code, 200)
        guest_html = guest_resp.content.decode('utf-8')
        self.assertIn('Pack Gamer Completo', guest_html)
        self.assertNotIn('Pack Borrador Oculto', guest_html)
        self.assertIn('proprint-hover-zoom', guest_html)

        # Staff: ve ambos packs
        self.client.force_login(self.staff)
        staff_resp = self.client.get(f'/product/{piece.slug}/')
        self.assertEqual(staff_resp.status_code, 200)
        staff_html = staff_resp.content.decode('utf-8')
        self.assertIn('Pack Gamer Completo', staff_html)
        self.assertIn('Pack Borrador Oculto', staff_html)

    def test_order_whatsapp_phone_resolution_and_crm_panel(self):
        cust = Customer.objects.create(branch=self.branch, name='Cliente Agenda', phone='612345678')
        o1 = Order.objects.create(
            branch=self.branch,
            client_name='Desde Phone',
            client_phone='699887766',
            order_date=datetime.date.today(),
        )
        o2 = Order.objects.create(
            branch=self.branch,
            client_name='Desde Contact Mixto',
            client_contact='655443322 · cliente@test.es',
            order_date=datetime.date.today(),
        )
        o3 = Order.objects.create(
            branch=self.branch,
            client_name='Desde Customer',
            customer=cust,
            order_date=datetime.date.today(),
        )
        self.assertEqual(o1.whatsapp_url, 'https://wa.me/34699887766')
        self.assertEqual(o2.whatsapp_url, 'https://wa.me/34655443322')
        self.assertEqual(o3.whatsapp_url, 'https://wa.me/34612345678')

        self.client.force_login(self.staff)
        crm_resp = self.client.get('/crm/')
        self.assertEqual(crm_resp.status_code, 200)
        crm_html = crm_resp.content.decode('utf-8')
        self.assertIn('id="sm-wa-template"', crm_html)
        self.assertIn('id="sm-wa-send-pdf-btn"', crm_html)
        self.assertIn('id="sm-wa-send-btn"', crm_html)
        self.assertIn('proprint-hover-zoom', crm_html)
        self.assertIn('function getClientFirstName', crm_html)
        self.assertIn('function openOrderWhatsAppForStatus', crm_html)
        self.assertNotIn('tu pedido #${order.id}', crm_html)


class Phase3FilesPendingCatalogAndShippingLabelsTestCase(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='phase3_staff', password='password123', is_staff=True, is_superuser=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={'name': 'España', 'is_main': True, 'is_active': True},
        )

    def test_multiple_3d_files_and_fonts_upload_download_delete(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import ProductFile

        prod = Product.objects.create(
            title='Trofeo Personalizable',
            description='Trofeo con tipografía',
            price=Decimal('22.00'),
            is_active=True,
        )
        self.client.force_login(self.staff)

        f1 = SimpleUploadedFile('base_trofeo.3mf', b'3mf-binary-content')
        f2 = SimpleUploadedFile('placa_frontal.stl', b'stl-binary-content')
        f3 = SimpleUploadedFile('FuenteEvento.ttf', b'ttf-font-content')

        resp = self.client.post(
            f'/product/{prod.slug}/edit/',
            data={
                'title': prod.title,
                'description': prod.description,
                'price': '22.00',
                'is_active': 'on',
                'pack_items_json': '[]',
                'extra_files': [f1, f2, f3],
            },
        )
        self.assertEqual(resp.status_code, 302)
        files = list(prod.files.all())
        self.assertEqual(len(files), 3)
        types_by_name = {f.file_name: f.file_type for f in files}
        self.assertEqual(types_by_name['trofeo-personalizable-1.3mf'], '3d')
        self.assertEqual(types_by_name['trofeo-personalizable-1.stl'], '3d')
        self.assertEqual(types_by_name['trofeo-personalizable-1.ttf'], 'font')

        # Detalle muestra los archivos
        detail_resp = self.client.get(f'/product/{prod.slug}/')
        self.assertEqual(detail_resp.status_code, 200)
        detail_html = detail_resp.content.decode('utf-8')
        self.assertIn('trofeo-personalizable-1.3mf', detail_html)
        self.assertIn('trofeo-personalizable-1.ttf', detail_html)

        # Descarga protegida para staff y bloqueada para anónimos
        font_file = next(f for f in files if f.file_type == 'font')
        dl_resp = self.client.get(f'/product/{prod.slug}/file/{font_file.id}/download/')
        self.assertEqual(dl_resp.status_code, 200)
        self.assertEqual(b''.join(dl_resp.streaming_content), b'ttf-font-content')

        self.client.logout()
        anon_dl = self.client.get(f'/product/{prod.slug}/file/{font_file.id}/download/')
        self.assertEqual(anon_dl.status_code, 302)

        # Eliminar un archivo individual
        self.client.force_login(self.staff)
        del_resp = self.client.post(f'/product-file/{font_file.id}/delete/')
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(prod.files.count(), 2)

        # Limpiar archivos de disco creados en media durante el test
        for pf in prod.files.all():
            if pf.file:
                pf.file.delete(save=False)

    def test_pending_catalog_from_order_and_publish_workflow(self):
        import json

        self.client.force_login(self.staff)
        post_data = {
            'client_name': 'Cliente Pieza Nueva',
            'order_date': str(datetime.date.today()),
            'status': 'Presupuestado',
            'branch_slug': 'espana',
            'pieces_json': json.dumps([{
                'description': 'Soporte Cámara Retro',
                'quantity': 2,
                'weight_grams': 45.5,
                'print_time_hours': 2,
                'print_time_minutes': 20,
                'extra_costs': 1.5,
                'unit_price': 19.90,
                'price': 39.80,
                'notes': 'Color negro mate',
                'save_to_pending_catalog': True,
            }]),
        }
        resp = self.client.post('/crm/order/new/', post_data)
        self.assertEqual(resp.status_code, 302)

        pending_prod = Product.objects.filter(title='Soporte Cámara Retro').first()
        self.assertIsNotNone(pending_prod)
        self.assertEqual(pending_prod.catalog_status, 'pending')
        self.assertFalse(pending_prod.is_active)
        self.assertEqual(pending_prod.weight_grams, 45.5)
        self.assertEqual(pending_prod.print_time_hours, 2.0)
        self.assertEqual(pending_prod.print_time_minutes, 20)
        self.assertEqual(pending_prod.price, Decimal('19.90'))

        item = OrderItem.objects.filter(order__client_name='Cliente Pieza Nueva').first()
        self.assertEqual(item.product_id, pending_prod.id)

        # No aparece en catálogo público pero sí en ?category=pendientes para staff y en buscador de pedidos
        public_resp = self.client.get('/')
        self.assertNotContains(public_resp, 'Soporte Cámara Retro')

        pend_resp = self.client.get('/?category=pendientes')
        self.assertContains(pend_resp, 'Soporte Cámara Retro')

        new_order_get = self.client.get('/crm/order/new/')
        catalog_items = json.loads(new_order_get.context['products_json'])
        pending_entry = next((p for p in catalog_items if p['title'] == 'Soporte Cámara Retro'), None)
        self.assertIsNotNone(pending_entry)
        self.assertTrue(pending_entry['is_pending'])

        # Completar y publicar desde product_edit
        pub_resp = self.client.post(
            f'/product/{pending_prod.slug}/edit/',
            data={
                'title': pending_prod.title,
                'description': 'Soporte diseñado e impreso en PETG.',
                'price': '19.90',
                'weight_grams': '45.5',
                'print_time_hours': '2',
                'print_time_minutes': '20',
                'pack_items_json': '[]',
                'publish_to_catalog': '1',
            },
        )
        self.assertEqual(pub_resp.status_code, 302)
        pending_prod.refresh_from_db()
        self.assertTrue(pending_prod.is_active)
        self.assertEqual(pending_prod.catalog_status, 'published')

        public_after = self.client.get('/')
        self.assertContains(public_after, 'Soporte Cámara Retro')

    def test_order_shipping_label_upload_view_and_delete(self):
        import json
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.staff)
        label_pdf = SimpleUploadedFile('etiqueta_wallapop.pdf', b'%PDF-1.4 fake wallapop label', content_type='application/pdf')

        resp = self.client.post(
            '/crm/order/new/',
            data={
                'client_name': 'Comprador Wallapop',
                'order_date': str(datetime.date.today()),
                'platform': 'Wallapop',
                'shipping': 'Inpost',
                'branch_slug': 'espana',
                'shipping_label': label_pdf,
                'pieces_json': json.dumps([{
                    'description': 'Llavero Wallapop',
                    'quantity': 1,
                    'unit_price': 8.0,
                    'price': 8.0,
                }]),
            },
        )
        self.assertEqual(resp.status_code, 302)
        order = Order.objects.get(client_name='Comprador Wallapop')
        self.assertTrue(bool(order.shipping_label))

        view_resp = self.client.get(f'/crm/order/{order.id}/shipping-label/')
        self.assertEqual(view_resp.status_code, 200)
        self.assertEqual(b''.join(view_resp.streaming_content), b'%PDF-1.4 fake wallapop label')

        # Reemplazar vía API
        new_label = SimpleUploadedFile('etiqueta_vinted.png', b'fake-png', content_type='image/png')
        up_resp = self.client.post(f'/crm/api/order/{order.id}/shipping-label/', {'shipping_label': new_label})
        self.assertEqual(up_resp.status_code, 200)
        self.assertTrue(up_resp.json()['success'])
        order.refresh_from_db()
        self.assertIn('etiqueta_vinted', order.shipping_label.name)

        # Eliminar vía API
        del_resp = self.client.post(f'/crm/api/order/{order.id}/shipping-label/', {'action': 'delete'})
        self.assertEqual(del_resp.status_code, 200)
        order.refresh_from_db()
        self.assertFalse(bool(order.shipping_label))


class PhoneFormattingWhatsAppAndCrmActiveFilterTestCase(TestCase):
    """Tests para limpieza de espacios en teléfonos, plantilla finalizada y filtro activo CRM."""

    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_phone', password='secret', is_staff=True, is_superuser=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={'name': 'España', 'is_main': True, 'is_active': True},
        )

    def test_phone_whitespace_stripped_on_models_and_endpoints(self):
        import json
        from .models import Customer

        # Model save strips spaces and tabs
        customer = Customer.objects.create(name='Cliente Espacios', phone=' +34 612\t34 56 78 ')
        self.assertEqual(customer.phone, '+34612345678')

        direct_order = Order.objects.create(
            client_name='Orden Directa',
            client_phone='654 11 22 33',
            order_date=datetime.date.today(),
            branch=self.branch,
        )
        self.assertEqual(direct_order.client_phone, '654112233')

        self.client.force_login(self.staff)

        # order_create_view strips spaces in client_phone
        resp_create = self.client.post(
            '/crm/order/new/',
            data={
                'client_name': 'Cliente Nuevo Espacios',
                'client_phone': '+34 699 88 77 66',
                'order_date': str(datetime.date.today()),
                'platform': 'WhatsApp',
                'shipping': 'En mano',
                'branch_slug': 'espana',
                'pieces_json': json.dumps([{
                    'description': 'Pieza prueba',
                    'quantity': 1,
                    'unit_price': 10.0,
                    'price': 10.0,
                }]),
            },
        )
        self.assertEqual(resp_create.status_code, 302)
        created_order = Order.objects.get(client_name='Cliente Nuevo Espacios')
        self.assertEqual(created_order.client_phone, '+34699887766')

        # update_order_full_api strips spaces in client_phone
        existing_item = created_order.items.first()
        resp_edit = self.client.post(
            f'/crm/api/order/{created_order.id}/edit/',
            data=json.dumps({
                'client_name': 'Cliente Nuevo Espacios',
                'client_phone': ' 600  111  222 ',
                'client_contact': '',
                'status': 'Presupuestado',
                'pieces': [{
                    'id': existing_item.id if existing_item else None,
                    'description': 'Pieza prueba',
                    'quantity': 1,
                    'unit_price': 10.0,
                    'total_price': 10.0,
                }],
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_edit.status_code, 200)
        created_order.refresh_from_db()
        self.assertEqual(created_order.client_phone, '600111222')

        # api_customer_save strips spaces in phone
        resp_cust = self.client.post(
            '/crm/api/customers/save/',
            data=json.dumps({
                'name': 'Cliente API',
                'phone': '677 88 99 00',
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_cust.status_code, 200)
        self.assertTrue(resp_cust.json()['success'])
        self.assertEqual(Customer.objects.get(name='Cliente API').phone, '677889900')

    def test_frontend_phone_strip_whatsapp_finalized_and_active_only_storage_hooks(self):
        self.client.force_login(self.staff)

        order_form_resp = self.client.get('/crm/order/new/')
        self.assertEqual(order_form_resp.status_code, 200)
        order_html = order_form_resp.content.decode('utf-8')
        self.assertIn("newPhoneInput", order_html)
        self.assertIn("this.value.replace(/\\s+/g, '')", order_html)

        crm_resp = self.client.get('/crm/')
        self.assertEqual(crm_resp.status_code, 200)
        crm_html = crm_resp.content.decode('utf-8')
        # Finalized WhatsApp message template
        self.assertIn('Esperamos que hayas quedado contento con tu pedido de ProPrint3D.', crm_html)
        self.assertIn('Nos ayudarías muchísimo dejándonos una breve reseña aquí:', crm_html)
        self.assertIn('https://g.page/r/CXSzfuDIA4BvEBM/review', crm_html)
        self.assertIn('¡Muchas gracias por tu confianza!', crm_html)
        # Phone input space stripping in CRM modal
        self.assertIn('bindStripSpacesOnPhoneInput', crm_html)
        # Active-only localStorage persistence replacing date filters
        self.assertIn('navigateCrmWithFilterParams', crm_html)
        self.assertIn("localStorage.setItem('crm_filter_active_only', '1')", crm_html)


class InPostTrackingAndKanbanCleanupTestCase(TestCase):
    """Tests para seguimiento InPost (Wallapop/general) y eliminación de botones extra en Kanban."""

    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_inpost', password='secret', is_staff=True, is_superuser=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={'name': 'España', 'is_main': True, 'is_active': True},
        )

    def test_inpost_and_correos_tracking_urls_on_order_model(self):
        # 1. Wallapop + Inpost con código de 8 dígitos
        wallapop_inpost = Order.objects.create(
            client_name='Cliente Wallapop InPost',
            client_phone='612345678',
            order_date=datetime.date.today(),
            platform='Wallapop',
            shipping='Inpost',
            tracking_number='77594481',
            branch=self.branch,
        )
        self.assertEqual(wallapop_inpost.tracking_carrier, 'inpost')
        self.assertEqual(wallapop_inpost.tracking_carrier_label, 'InPost')
        expected_wallapop_url = 'https://www.inpost.es/segimiento-de-paquete/?ens=M1WALLAP34&exp=77594481&language=ES'
        self.assertEqual(wallapop_inpost.tracking_url, expected_wallapop_url)
        self.assertEqual(wallapop_inpost.correos_tracking_url, expected_wallapop_url)

        # 2. Directo/Vinted + Inpost (sin ens=M1WALLAP34)
        direct_inpost = Order.objects.create(
            client_name='Cliente Directo InPost',
            order_date=datetime.date.today(),
            platform='Directo',
            shipping='Inpost',
            tracking_number='88112233',
            branch=self.branch,
        )
        self.assertEqual(direct_inpost.tracking_carrier, 'inpost')
        self.assertEqual(
            direct_inpost.tracking_url,
            'https://www.inpost.es/segimiento-de-paquete/?exp=88112233&language=ES',
        )

        # 3. Wallapop con envío sin especificar pero código numérico puro -> autodetecta InPost
        auto_inpost = Order.objects.create(
            client_name='Cliente Auto InPost',
            order_date=datetime.date.today(),
            platform='Wallapop Elyest',
            shipping='',
            tracking_number='77594481',
            branch=self.branch,
        )
        self.assertEqual(auto_inpost.tracking_carrier, 'inpost')
        self.assertEqual(auto_inpost.tracking_url, expected_wallapop_url)

        # 4. Wallapop enviado por Correos -> sigue usando localizador de Correos
        wallapop_correos = Order.objects.create(
            client_name='Cliente Wallapop Correos',
            order_date=datetime.date.today(),
            platform='Wallapop',
            shipping='Correos',
            tracking_number='PK8MRM982118319R',
            branch=self.branch,
        )
        self.assertEqual(wallapop_correos.tracking_carrier, 'correos')
        self.assertEqual(wallapop_correos.tracking_carrier_label, 'Correos')
        self.assertEqual(
            wallapop_correos.tracking_url,
            'https://www.correos.es/es/es/herramientas/localizador/envios/detalle?tracking-number=PK8MRM982118319R',
        )

    def test_api_update_order_shipping_supports_inpost_and_kanban_removes_buttons(self):
        import json

        order = Order.objects.create(
            client_name='Comprador InPost CRM',
            client_phone='655443322',
            order_date=datetime.date.today(),
            platform='Wallapop',
            shipping='Correos',
            status='Realizado',
            branch=self.branch,
        )
        OrderItem.objects.create(order=order, description='Soporte Mando', quantity=1, price=Decimal('15.00'))

        self.client.force_login(self.staff)
        resp = self.client.post(
            f'/crm/api/order/{order.id}/shipping/',
            data=json.dumps({
                'shipping': 'Inpost',
                'correos_tracking_number': '77594481',
                'mark_as_shipped': True,
            }),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['success'])
        self.assertEqual(payload['shipping'], 'Inpost')
        self.assertEqual(payload['tracking_carrier'], 'inpost')
        self.assertEqual(
            payload['correos_tracking_url'],
            'https://www.inpost.es/segimiento-de-paquete/?ens=M1WALLAP34&exp=77594481&language=ES',
        )

        # Pedido sin tracking para confirmar que + Tracking / 58mm / Copiar Dir. ya no están en las tarjetas Kanban
        order_no_track = Order.objects.create(
            client_name='Sin Tracking Kanban',
            client_phone='611223344',
            order_date=datetime.date.today(),
            platform='Directo',
            shipping='Inpost',
            status='Realizado',
            branch=self.branch,
        )
        OrderItem.objects.create(order=order_no_track, description='Llavero', quantity=1, price=Decimal('5.00'))

        crm_resp = self.client.get('/crm/?active_only=1')
        self.assertEqual(crm_resp.status_code, 200)
        crm_html = crm_resp.content.decode('utf-8')

        kanban_section = crm_html.split('class="flex overflow-x-auto gap-4 pb-4 kanban-board"')[1].split('id="metrics-computed-count-label"')[0]
        self.assertIn('https://www.inpost.es/segimiento-de-paquete/?ens=M1WALLAP34&amp;exp=77594481&amp;language=ES', kanban_section)
        self.assertNotIn('+ Tracking', kanban_section)
        self.assertNotIn('Copiar Dir.', kanban_section)
        self.assertNotIn('58mm', kanban_section)

        # Resumen modal y helper JS siguen presentes con soporte InPost
        self.assertIn('resolveOrderTrackingInfo', crm_html)
        self.assertIn('sm-modal-quick-tracking-btn', crm_html)
        self.assertIn('sm-modal-thermal-label-btn', crm_html)
        self.assertIn('sm-modal-copy-addr-btn', crm_html)

    def test_crm_active_only_session_and_bookmark_persistence(self):
        """Verifica persistencia de active_only en sesión y prioridad sobre URLs de fechas antiguas."""
        self.client.force_login(self.staff)

        # 1. Usuario filtra por fechas explícitamente desde el panel (date_apply=1)
        resp_dates = self.client.get('/crm/?month_from=9&year_from=2026&month_to=11&year_to=2026&date_apply=1')
        self.assertEqual(resp_dates.status_code, 200)
        self.assertEqual(self.client.session.get('crm_filter_mode'), 'dates')
        html_dates = resp_dates.content.decode('utf-8')
        self.assertIn('Solo pedidos activos (sin cobrar)', html_dates)

        # 2. Usuario activa "Solo activos (Todas las fechas)"
        resp_active = self.client.get('/crm/?active_only=1')
        self.assertEqual(resp_active.status_code, 200)
        self.assertEqual(self.client.session.get('crm_filter_mode'), 'active_only')
        html_active = resp_active.content.decode('utf-8')
        self.assertIn('Solo activos (Todas las fechas)', html_active)

        # 3. Al volver a entrar a /crm/ sin parámetros, la sesión mantiene active_only=True inmediatamente
        resp_reenter = self.client.get('/crm/')
        self.assertEqual(resp_reenter.status_code, 200)
        reenter_html = resp_reenter.content.decode('utf-8')
        self.assertIn('Solo activos (Todas las fechas)', reenter_html)
        self.assertIn('const SERVER_ACTIVE_ONLY = true;', reenter_html)
        self.assertIn('syncCrmFilterState', reenter_html)
        self.assertIn('pageshow', reenter_html)

        # 4. Un marcador antiguo sin date_apply no pisa crm_filter_mode='active_only'
        self.client.get('/crm/?month_from=9&year_from=2026&month_to=11&year_to=2026')
        self.assertEqual(self.client.session.get('crm_filter_mode'), 'active_only')

        # 5. Restablecer limpia la sesión correctamente
        resp_reset = self.client.get('/crm/?reset_filters=1')
        self.assertEqual(resp_reset.status_code, 200)
        self.assertEqual(self.client.session.get('crm_filter_mode'), 'all')
        self.assertIn('Solo pedidos activos (sin cobrar)', resp_reset.content.decode('utf-8'))


class PerformanceAndDropzoneTestCase(TestCase):
    """Tests para optimizaciones de carga (GZip, WebP, lazy catalog, caché) y drag-and-drop de etiquetas."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.staff = User.objects.create_user(
            username='staff_perf', password='secret', is_staff=True, is_superuser=True
        )
        self.branch, _ = Branch.objects.get_or_create(
            slug='espana',
            defaults={'name': 'España', 'is_main': True, 'is_active': True},
        )

    def test_gzip_webp_assets_and_lazy_crm_catalog(self):
        from django.conf import settings
        import os

        self.assertIn('django.middleware.gzip.GZipMiddleware', settings.MIDDLEWARE)
        self.assertTrue(os.path.exists(os.path.join(settings.BASE_DIR, 'static/images/logo_square_nav.webp')))
        self.assertTrue(os.path.exists(os.path.join(settings.BASE_DIR, 'static/images/hero_3d_render.webp')))

        prod_active = Product.objects.create(
            title='Producto Activo Lazy',
            description='Desc',
            price=Decimal('12.00'),
            is_active=True,
        )
        prod_pending = Product.objects.create(
            title='Producto Pendiente Lazy',
            description='',
            price=Decimal('9.00'),
            is_active=False,
            catalog_status='pending',
        )

        # Catálogo público incluye webp y compresión gzip sin fallos
        import gzip
        cat_resp = self.client.get('/', HTTP_ACCEPT_ENCODING='gzip')
        self.assertEqual(cat_resp.status_code, 200)
        if cat_resp.headers.get('Content-Encoding') == 'gzip':
            cat_html = gzip.decompress(cat_resp.content).decode('utf-8')
        else:
            cat_html = cat_resp.content.decode('utf-8')
        self.assertIn('logo_square_nav.webp', cat_html)
        self.assertIn('hero_3d_render.webp', cat_html)
        self.assertIn('initProPrintDropzone', cat_html)

        # CRM usa carga diferida para productos y expone /crm/api/catalog-products/
        self.client.force_login(self.staff)
        crm_resp = self.client.get('/crm/')
        self.assertEqual(crm_resp.status_code, 200)
        crm_html = crm_resp.content.decode('utf-8')
        self.assertIn('ensureCatalogProductsLoaded', crm_html)
        self.assertEqual(crm_resp.context['products_json'], '[]')
        self.assertIn('quick-ship-label-dropzone', crm_html)
        self.assertIn('edit-ship-label-dropzone', crm_html)

        api_resp = self.client.get('/crm/api/catalog-products/')
        self.assertEqual(api_resp.status_code, 200)
        api_data = api_resp.json()
        self.assertTrue(api_data['success'])
        titles = {p['title'] for p in api_data['products']}
        self.assertIn(prod_active.title, titles)
        self.assertIn(prod_pending.title, titles)

        # Nuevo pedido incluye dropzone para etiqueta
        new_resp = self.client.get('/crm/order/new/')
        self.assertEqual(new_resp.status_code, 200)
        self.assertIn('new-ship-label-dropzone', new_resp.content.decode('utf-8'))

    def test_order_cached_properties_invalidate_on_save_and_category_cache_resets(self):
        from django.core.cache import cache
        from .models import Category

        order = Order.objects.create(
            client_name='Cliente Cache',
            client_phone='612345678',
            order_date=datetime.date.today(),
            status='En proceso',
            price=Decimal('40.00'),
            total_cost=Decimal('10.00'),
            branch=self.branch,
        )
        self.assertEqual(order.profit, Decimal('30.00'))

        # Al actualizar y guardar, _clear_cached_properties limpia el cache
        order.price = Decimal('55.00')
        order.save()
        self.assertEqual(order.profit, Decimal('45.00'))

        # Señal de Category invalida proprint3d:all_categories
        self.client.get('/')
        self.assertIsNotNone(cache.get('proprint3d:all_categories'))
        Category.objects.create(name='Categoría Nueva Cache')
        self.assertIsNone(cache.get('proprint3d:all_categories'))

    def test_kanban_buttons_per_status_and_no_auto_shipped_checkbox(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        statuses = ['Presupuestado', 'En proceso', 'Realizado', 'Enviado', 'Entregado']
        for st in statuses:
            kwargs = {
                'client_name': f'Cliente {st}',
                'client_phone': '612345678',
                'order_date': datetime.date.today(),
                'status': st,
                'price': Decimal('20.00'),
                'branch': self.branch,
            }
            if st == 'Realizado':
                kwargs['shipping_label'] = SimpleUploadedFile('etiqueta_qr.png', b'png-bytes', content_type='image/png')
            if st == 'Enviado':
                kwargs['shipping'] = 'Inpost'
                kwargs['platform'] = 'Wallapop'
                kwargs['tracking_number'] = '77594481'
            o = Order.objects.create(**kwargs)
            OrderItem.objects.create(order=o, description=f'Pieza {st}', quantity=1, price=Decimal('20.00'), status=st)

        self.client.force_login(self.staff)
        resp = self.client.get('/crm/?active_only=1')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')

        # 1. El modal de tracking ya no tiene checkbox de marcar como enviado
        self.assertNotIn('quick-ship-mark-as-shipped', html)
        self.assertIn('mark_as_shipped: false', html)

        # 2. Botones exactos por cada columna Kanban
        kanban_html = html.split('class="flex overflow-x-auto gap-4 pb-4 kanban-board"')[1].split('id="metrics-computed-count-label"')[0]
        col_pres = kanban_html.split('<!-- Columna Kanban: Presupuestado -->')[1].split('<!-- Columna Kanban: En proceso -->')[0]
        self.assertIn('Fabricar', col_pres)
        self.assertIn('Mover', col_pres)
        self.assertIn('PDF', col_pres)

        col_proc = kanban_html.split('<!-- Columna Kanban: En proceso -->')[1].split('<!-- Columna Kanban: Realizado -->')[0]
        self.assertIn('Realizado', col_proc)
        self.assertIn('Mover', col_proc)
        self.assertNotIn('PDF', col_proc)

        col_real = kanban_html.split('<!-- Columna Kanban: Realizado -->')[1].split('<!-- Columna Kanban: Enviado -->')[0]
        self.assertIn('Enviar', col_real)
        self.assertIn('Mover', col_real)
        self.assertIn('Etiqueta', col_real)
        self.assertNotIn('PDF', col_real)

        col_env = kanban_html.split('<!-- Columna Kanban: Enviado -->')[1].split('<!-- Columna Kanban: Entregado -->')[0]
        self.assertIn('Cobrado', col_env)
        self.assertIn('Mover', col_env)
        self.assertIn('Detalles', col_env)
        self.assertIn('Seguimiento', col_env)

        col_ent = kanban_html.split('<!-- Columna Kanban: Entregado -->')[1]
        self.assertIn('Cobrado', col_ent)
        self.assertIn('Mover', col_ent)
        self.assertIn('Detalles', col_ent)
        self.assertNotIn('Seguimiento', col_ent)


class PrivateCategoryTestCase(TestCase):
    def setUp(self):
        from .models import Category, Product, ProductImage
        self.staff_user = User.objects.create_user(
            username='admin_priv',
            password='password123',
            is_staff=True,
        )
        self.public_cat = Category.objects.create(name='Decoración', slug='decoracion', is_private=False)
        self.private_cat = Category.objects.create(name='GTA VI', slug='gta-vi', is_private=True)

        self.public_prod = Product.objects.create(
            title='Jarrón Geométrico',
            description='Pieza decorativa',
            price=15.00,
            is_active=True,
        )
        self.public_prod.categories.add(self.public_cat)

        self.private_prod = Product.objects.create(
            title='Llavero Vice City',
            description='Pieza exclusiva',
            price=9.50,
            is_active=True,
        )
        self.private_prod.categories.add(self.private_cat)

    def _create_test_image(self, filename='test.png'):
        from PIL import Image
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = io.BytesIO()
        Image.new('RGB', (40, 40), color='red').save(buf, format='PNG')
        return SimpleUploadedFile(filename, buf.getvalue(), content_type='image/png')

    def test_private_category_hidden_from_public_views_and_feeds(self):
        from django.urls import reverse
        # Catálogo principal
        resp = self.client.get(reverse('catalog'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Jarrón Geométrico')
        self.assertNotContains(resp, 'Llavero Vice City')
        self.assertNotContains(resp, 'GTA VI')

        # Búsqueda en vivo
        resp_search = self.client.get(reverse('catalog_search_api'), {'q': 'Vice'})
        self.assertEqual(resp_search.status_code, 200)
        data = resp_search.json()
        self.assertEqual(data['total_count'], 0)
        self.assertEqual(data['suggestions'], [])

        # Ficha de producto
        resp_detail = self.client.get(reverse('product_detail', kwargs={'slug': self.private_prod.slug}))
        self.assertEqual(resp_detail.status_code, 404)

        # Sitemap
        resp_sitemap = self.client.get('/sitemap.xml')
        self.assertEqual(resp_sitemap.status_code, 200)
        self.assertContains(resp_sitemap, self.public_prod.slug)
        self.assertNotContains(resp_sitemap, self.private_prod.slug)

        # Feed WhatsApp/Meta
        resp_feed = self.client.get(reverse('whatsapp_catalog_feed'))
        self.assertEqual(resp_feed.status_code, 200)
        self.assertContains(resp_feed, 'Jarrón Geométrico')
        self.assertNotContains(resp_feed, 'Llavero Vice City')

        # Carrito
        resp_cart = self.client.post(reverse('add_to_cart', kwargs={'product_id': self.private_prod.id}))
        self.assertEqual(resp_cart.status_code, 404)

    def test_staff_can_view_private_category_and_products(self):
        from django.urls import reverse
        self.client.login(username='admin_priv', password='password123')
        resp = self.client.get(reverse('catalog'), {'category': 'gta-vi'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Llavero Vice City')
        self.assertContains(resp, 'GTA VI')

        resp_detail = self.client.get(reverse('product_detail', kwargs={'slug': self.private_prod.slug}))
        self.assertEqual(resp_detail.status_code, 200)
        self.assertContains(resp_detail, 'Llavero Vice City')

    def test_private_media_moves_and_requires_staff(self):
        import os
        import tempfile
        from django.test import override_settings
        from .models import Product, ProductImage

        with tempfile.TemporaryDirectory() as tmp_media, tempfile.TemporaryDirectory() as tmp_priv:
            with override_settings(MEDIA_ROOT=tmp_media, PRIVATE_MEDIA_ROOT=tmp_priv):
                prod = Product.objects.create(
                    title='Figura Secreta',
                    description='Con imagen',
                    price=20.00,
                    is_active=True,
                    main_image=self._create_test_image('secreto.png'),
                )
                ProductImage.objects.create(product=prod, image=self._create_test_image('galeria.png'))

                old_main_path = prod.main_image.path
                self.assertTrue(os.path.exists(old_main_path))
                self.assertTrue(prod.main_image.url.startswith('/media/'))

                # Asignar a categoría privada mueve archivos a PRIVATE_MEDIA_ROOT
                prod.categories.add(self.private_cat)
                prod.refresh_from_db()
                gal = prod.images.first()

                self.assertFalse(os.path.exists(old_main_path))
                self.assertTrue(os.path.exists(prod.main_image.path))
                self.assertTrue(prod.main_image.url.startswith('/private-media/'))
                self.assertTrue(gal.image.url.startswith('/private-media/'))

                # Público recibe 404 en /private-media/
                resp_anon = self.client.get(prod.main_image.url)
                self.assertEqual(resp_anon.status_code, 404)

                # Staff recibe 200 con Cache-Control privado
                self.client.login(username='admin_priv', password='password123')
                resp_staff = self.client.get(prod.main_image.url)
                self.assertEqual(resp_staff.status_code, 200)
                self.assertIn('no-store', resp_staff.headers.get('Cache-Control', ''))
                resp_staff.close()

    def test_publish_catalog_pdf_rejects_private_category(self):
        from django.core.files.base import ContentFile
        from django.urls import reverse
        from proprint3d.models import PublishedCatalog

        self.client.login(username='admin_priv', password='password123')
        resp = self.client.post(
            reverse('publish_catalog_pdf_api'),
            {'cache_key': 'no_existe', 'category_slugs': 'gta-vi'},
        )
        # Aunque no esté en caché o sí esté, si validamos categoría privada debe rechazar
        self.assertIn(resp.status_code, (400,))

        # Defensa en profundidad en la vista pública de PDF publicado
        pub = PublishedCatalog.objects.create(
            title='GTA Privado',
            slug='gta-privado-test',
            category_slugs='gta-vi',
        )
        pub.pdf_file.save('test.pdf', ContentFile(b'%PDF-1.4 test'), save=True)
        try:
            self.client.logout()
            resp_pub = self.client.get(reverse('public_published_catalog_pdf', kwargs={'slug': pub.slug}))
            self.assertEqual(resp_pub.status_code, 404)
        finally:
            pub.pdf_file.delete(save=False)

    def test_crm_gestion_menu_shows_admin_taller_only_to_superuser(self):
        from django.urls import reverse
        # Staff normal no ve /gestion-taller/
        self.client.login(username='admin_priv', password='password123')
        resp_staff = self.client.get(reverse('crm_dashboard'))
        self.assertEqual(resp_staff.status_code, 200)
        self.assertNotContains(resp_staff, reverse('admin:index'))

        # Superuser sí ve /gestion-taller/
        superuser = User.objects.create_superuser(
            username='super_admin',
            email='super@example.com',
            password='password123',
        )
        self.client.force_login(superuser)
        resp_super = self.client.get(reverse('crm_dashboard'))
        self.assertEqual(resp_super.status_code, 200)
        self.assertContains(resp_super, reverse('admin:index'))

    def test_sync_private_media_command_removes_residual_media_files(self):
        import os
        import shutil
        import tempfile
        from django.core.management import call_command
        from django.test import override_settings
        from .models import Product

        with tempfile.TemporaryDirectory() as tmp_media, tempfile.TemporaryDirectory() as tmp_priv:
            with override_settings(MEDIA_ROOT=tmp_media, PRIVATE_MEDIA_ROOT=tmp_priv):
                prod = Product.objects.create(
                    title='Producto Residual',
                    description='Test limpieza',
                    price=10.00,
                    is_active=True,
                    main_image=self._create_test_image('residual.png'),
                )
                old_public_path = prod.main_image.path
                prod.categories.add(self.private_cat)
                prod.refresh_from_db()

                # Simular una copia residual olvidada en MEDIA_ROOT
                os.makedirs(os.path.dirname(old_public_path), exist_ok=True)
                shutil.copy2(prod.main_image.path, old_public_path)
                self.assertTrue(os.path.exists(old_public_path))

                call_command('sync_private_media', category='gta-vi')
                self.assertFalse(os.path.exists(old_public_path))
                self.assertTrue(os.path.exists(prod.main_image.path))


class KanbanPaidAndCarrierBadgeTestCase(TestCase):
    """Tests para marcar cobrado sin mover de columna y badge de empresa de envío en Kanban."""

    def setUp(self):
        from django.urls import reverse as _reverse
        import json as _json
        self._reverse = _reverse
        self._json = _json
        self.staff_user = User.objects.create_user(
            username='crm_staff_test',
            password='password123',
            is_staff=True,
        )
        self.client.force_login(self.staff_user)

    def test_mark_paid_without_moving_status(self):
        order = Order.objects.create(
            order_date=datetime.date.today(),
            client_name='Cliente Enviado Cobrado',
            description='Pieza test',
            price=Decimal('25.00'),
            status='Enviado',
        )
        url = self._reverse('update_order_payment_api', args=[order.id])
        resp = self.client.post(
            url,
            data=self._json.dumps({
                'mark_paid': True,
                'final_payment_method': 'Bizum',
                'payment_notes': 'Pagado antes de llegar',
            }),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['success'])
        self.assertTrue(payload['is_paid'])
        self.assertEqual(payload['status'], 'Enviado')

        order.refresh_from_db()
        self.assertTrue(order.is_paid)
        self.assertTrue(order.is_fully_paid)
        self.assertIsNotNone(order.paid_date)
        self.assertEqual(order.status, 'Enviado')
        self.assertEqual(order.final_payment_method, 'Bizum')

        dash = self.client.get(self._reverse('crm_dashboard'))
        self.assertEqual(dash.status_code, 200)
        html = dash.content.decode('utf-8')
        self.assertIn('💰 Cobrado', html)
        self.assertIn('modal-keep-status', html)

    def test_quick_carrier_update_and_badge_rendering(self):
        order_realizado = Order.objects.create(
            order_date=datetime.date.today(),
            client_name='Cliente Realizado',
            description='Pieza 1',
            price=Decimal('15.00'),
            status='Realizado',
            shipping='Vinted Go',
        )
        order_enviado = Order.objects.create(
            order_date=datetime.date.today(),
            client_name='Cliente Enviado',
            description='Pieza 2',
            price=Decimal('18.00'),
            status='Enviado',
            shipping='Correos',
        )

        self.assertEqual(order_realizado.shipping_badge_info['label'], 'Vinted Go')
        self.assertIn('bg-teal-100', order_realizado.shipping_badge_info['css'])
        self.assertEqual(order_enviado.shipping_badge_info['label'], 'Correos')
        self.assertIn('bg-amber-100', order_enviado.shipping_badge_info['css'])

        url = self._reverse('api_update_order_shipping', args=[order_realizado.id])
        resp = self.client.post(
            url,
            data=self._json.dumps({'shipping': 'En mano'}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['success'])
        self.assertEqual(resp.json()['shipping'], 'En mano')

        order_realizado.refresh_from_db()
        self.assertEqual(order_realizado.shipping, 'En mano')
        self.assertEqual(order_realizado.status, 'Realizado')

        dash = self.client.get(self._reverse('crm_dashboard'))
        self.assertEqual(dash.status_code, 200)
        html = dash.content.decode('utf-8')
        self.assertIn(f'openQuickCarrierModal({order_realizado.id})', html)
        self.assertIn(f'openQuickCarrierModal({order_enviado.id})', html)
        self.assertIn('quick-carrier-modal', html)

    def test_quick_platform_update_and_customer_notes(self):
        customer = Customer.objects.create(
            name='Cliente Notas Test',
            phone='612345678',
            platform='WhatsApp',
            notes='Prefiere entrega por la tarde',
        )
        order = Order.objects.create(
            order_date=datetime.date.today(),
            client_name=customer.name,
            customer=customer,
            description='Pieza plataforma',
            price=Decimal('22.00'),
            status='En proceso',
            platform='Wallapop',
        )

        self.assertEqual(order.platform_badge_info['label'], 'Wallapop')
        self.assertIn('bg-cyan-100', order.platform_badge_info['css'])

        url_plat = self._reverse('api_update_order_platform', args=[order.id])
        resp = self.client.post(
            url_plat,
            data=self._json.dumps({'platform': 'WhatsApp'}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['success'])
        self.assertEqual(resp.json()['platform'], 'WhatsApp')

        order.refresh_from_db()
        self.assertEqual(order.platform, 'WhatsApp')
        self.assertIn('bg-emerald-100', order.platform_badge_info['css'])

        # Actualizar notas del cliente desde update_order_full_api
        url_full = self._reverse('update_order_full_api', args=[order.id])
        resp_full = self.client.post(
            url_full,
            data=self._json.dumps({
                'client_name': customer.name,
                'order_date': order.order_date.isoformat(),
                'customer_id': customer.id,
                'customer_notes': 'Prefiere entrega por la tarde · Paga por Bizum',
                'pieces': [{'description': 'Pieza plataforma', 'quantity': 1, 'unit_price': 22, 'price': 22}],
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_full.status_code, 200, resp_full.content.decode('utf-8'))
        customer.refresh_from_db()
        self.assertEqual(customer.notes, 'Prefiere entrega por la tarde · Paga por Bizum')

        dash = self.client.get(self._reverse('crm_dashboard'))
        self.assertEqual(dash.status_code, 200)
        html = dash.content.decode('utf-8')
        self.assertIn(f'openQuickPlatformModal({order.id})', html)
        self.assertIn('quick-platform-modal', html)
        self.assertIn('edit-order-customer-notes', html)
        self.assertIn('Prefiere entrega por la tarde', html)
        self.assertIn('getDefaultFinalPaymentMethod', html)

        label_resp = self.client.get(self._reverse('order_thermal_label', args=[order.id]))
        self.assertEqual(label_resp.status_code, 200)
        label_html = label_resp.content.decode('utf-8')
        self.assertIn(f'<title>#{order.id} - {customer.name}</title>', label_html)
        self.assertIn('<input type="checkbox" id="chk-section-internal" onchange="syncLabelSections()">', label_html)

    def test_custom_total_price_and_discount_ui(self):
        order = Order.objects.create(
            order_date=datetime.date.today(),
            client_name='Cliente Descuento',
            description='Pieza 20 euros',
            price=Decimal('20.00'),
            status='Presupuestado',
        )
        url_full = self._reverse('update_order_full_api', args=[order.id])
        resp_full = self.client.post(
            url_full,
            data=self._json.dumps({
                'client_name': 'Cliente Descuento',
                'order_date': order.order_date.isoformat(),
                'custom_total_price': '17.00',
                'pieces': [{'description': 'Pieza 20 euros', 'quantity': 1, 'unit_price': 20, 'price': 20}],
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_full.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.price, Decimal('17.00'))
        self.assertIsNotNone(order.discount_info)
        self.assertEqual(order.discount_info['discount_percent'], 15)
        self.assertEqual(order.discount_info['discount_amount'], Decimal('3.00'))
        self.assertEqual(order.discount_info['original_price'], Decimal('20.00'))

        pdf_resp = self.client.get(self._reverse('generate_order_quote_pdf', args=[order.id]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')

        create_resp = self.client.post(
            self._reverse('order_create'),
            data={
                'client_name': 'Nuevo Descuento',
                'order_date': datetime.date.today().isoformat(),
                'pieces_json': self._json.dumps([
                    {'description': 'Pieza 30', 'quantity': 1, 'unit_price': 30, 'price': 30}
                ]),
                'custom_total_price': '25.50',
            },
        )
        self.assertEqual(create_resp.status_code, 302)
        new_order = Order.objects.get(client_name='Nuevo Descuento')
        self.assertEqual(new_order.price, Decimal('25.50'))

        form_html = self.client.get(self._reverse('order_create')).content.decode('utf-8')
        self.assertIn('new-order-custom-total-input', form_html)
        self.assertIn('applyNewOrderDiscount(10)', form_html)
        self.assertIn('applyNewOrderDiscount(15)', form_html)
        self.assertIn('applyNewOrderDiscount(20)', form_html)

        dash_html = self.client.get(self._reverse('crm_dashboard')).content.decode('utf-8')
        self.assertIn('edit-order-custom-total-input', dash_html)
        self.assertIn('applyEditOrderDiscount(10)', dash_html)
        self.assertIn('applyEditOrderDiscount(15)', dash_html)
        self.assertIn('applyEditOrderDiscount(20)', dash_html)
        self.assertIn('Precio original', dash_html)
        self.assertIn('-15%', dash_html)

    def test_discount_preserved_when_order_or_item_status_changes(self):
        order = Order.objects.create(
            order_date=datetime.date.today(),
            client_name='Cliente Envio Descuento',
            description='Pieza 20 euros',
            price=Decimal('20.00'),
            status='Presupuestado',
        )
        resp_full = self.client.post(
            self._reverse('update_order_full_api', args=[order.id]),
            data=self._json.dumps({
                'client_name': 'Cliente Envio Descuento',
                'order_date': order.order_date.isoformat(),
                'custom_total_price': '17.00',
                'pieces': [{'description': 'Pieza 20 euros', 'quantity': 2, 'unit_price': 10, 'price': 20}],
            }),
            content_type='application/json',
        )
        self.assertEqual(resp_full.status_code, 200)
        order.refresh_from_db()
        item = order.items.first()
        self.assertEqual(order.price, Decimal('17.00'))

        # Cambiar progreso de la pieza no debe borrar el descuento
        resp_prog = self.client.post(
            self._reverse('update_item_progress_api', args=[item.id]),
            data=self._json.dumps({'delta': 1}),
            content_type='application/json',
        )
        self.assertEqual(resp_prog.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.price, Decimal('17.00'))

        # Cambiar coste de la pieza no debe borrar el descuento
        resp_cost = self.client.post(
            self._reverse('update_item_cost_api', args=[item.id]),
            data=self._json.dumps({'cost': '4.50'}),
            content_type='application/json',
        )
        self.assertEqual(resp_cost.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.price, Decimal('17.00'))
        self.assertEqual(order.total_cost, Decimal('4.50'))

        # Mover pieza/pedido a Enviado, Entregado, Cobrado debe mantener el descuento
        for st in ['En proceso', 'Realizado', 'Enviado', 'Entregado', 'Cobrado']:
            resp_item = self.client.post(
                self._reverse('update_item_status_api', args=[item.id]),
                data=self._json.dumps({'status': st}),
                content_type='application/json',
            )
            self.assertEqual(resp_item.status_code, 200)
            order.refresh_from_db()
            self.assertEqual(order.status, st)
            self.assertEqual(order.price, Decimal('17.00'))
            self.assertIsNotNone(order.discount_info)
            self.assertEqual(order.discount_info['discount_amount'], Decimal('3.00'))


class ProductMediaRenamingTestCase(TestCase):
    def _make_image(self, name='foto.png'):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = io.BytesIO()
        Image.new('RGB', (40, 40), color=(120, 180, 220)).save(buf, format='PNG')
        return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')

    def test_new_uploads_are_renamed_with_product_slug_and_simple_numbering(self):
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        from .models import ProductFile, ProductImage

        with tempfile.TemporaryDirectory() as media_dir, tempfile.TemporaryDirectory() as priv_dir:
            with override_settings(MEDIA_ROOT=media_dir, PRIVATE_MEDIA_ROOT=priv_dir):
                prod = Product.objects.create(
                    title='Llavero Personalizado',
                    description='Prueba de renombrado',
                    price=Decimal('9.50'),
                    main_image=self._make_image('IMG_20261217.png'),
                    model_file=SimpleUploadedFile('archivo_original.3mf', b'3mf-legacy'),
                )
                self.assertEqual(prod.main_image.name, 'products/llavero-personalizado.jpg')
                self.assertEqual(prod.model_file.name, 'models_3d/llavero-personalizado.3mf')

                g1 = ProductImage.objects.create(product=prod, image=self._make_image('WhatsApp1.png'))
                g2 = ProductImage.objects.create(product=prod, image=self._make_image('WhatsApp2.png'))
                self.assertEqual(g1.image.name, 'products/gallery/llavero-personalizado-1.jpg')
                self.assertEqual(g2.image.name, 'products/gallery/llavero-personalizado-2.jpg')

                f1 = ProductFile.objects.create(product=prod, file=SimpleUploadedFile('pieza_a.3mf', b'3mf-1'))
                f2 = ProductFile.objects.create(product=prod, file=SimpleUploadedFile('pieza_b.3mf', b'3mf-2'))
                self.assertEqual(f1.file.name, 'models_3d/llavero-personalizado-1.3mf')
                self.assertEqual(f1.original_name, 'llavero-personalizado-1.3mf')
                self.assertEqual(f2.file.name, 'models_3d/llavero-personalizado-2.3mf')
                self.assertEqual(f2.original_name, 'llavero-personalizado-2.3mf')

    def test_rename_product_media_command_renames_existing_public_and_private_files(self):
        import os
        import tempfile
        from django.core.management import call_command
        from django.test import override_settings
        from .models import Category, ProductFile, ProductImage

        with tempfile.TemporaryDirectory() as media_dir, tempfile.TemporaryDirectory() as priv_dir:
            with override_settings(MEDIA_ROOT=media_dir, PRIVATE_MEDIA_ROOT=priv_dir):
                priv_cat = Category.objects.create(name='Privada Test', is_private=True)
                prod = Product.objects.create(
                    title='Figura Exclusiva',
                    description='Con archivos antiguos',
                    price=Decimal('25.00'),
                )
                prod.categories.add(priv_cat)

                # Simular archivos antiguos en disco y en BD
                old_main = 'private/products/DSC_9999.jpg'
                old_gal = 'private/products/gallery/IMG_8888.jpg'
                old_pf = 'models_3d/modelo_viejo.3mf'

                for root, rel, data in [
                    (priv_dir, 'products/DSC_9999.jpg', b'img-main'),
                    (priv_dir, 'products/gallery/IMG_8888.jpg', b'img-gal'),
                    (media_dir, old_pf, b'3mf-data'),
                ]:
                    full = os.path.join(root, rel)
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, 'wb') as fh:
                        fh.write(data)

                Product.objects.filter(pk=prod.pk).update(main_image=old_main)
                g = ProductImage(product=prod)
                g.image.name = old_gal
                ProductImage.objects.bulk_create([g])
                g = ProductImage.objects.get(product=prod)

                pf = ProductFile(product=prod, original_name='modelo_viejo.3mf', file_type='3d')
                pf.file.name = old_pf
                ProductFile.objects.bulk_create([pf])
                pf = ProductFile.objects.get(product=prod)

                call_command('rename_product_media')

                prod.refresh_from_db()
                g.refresh_from_db()
                pf.refresh_from_db()

                self.assertEqual(prod.main_image.name, 'private/products/figura-exclusiva.jpg')
                self.assertEqual(g.image.name, 'private/products/gallery/figura-exclusiva-1.jpg')
                self.assertEqual(pf.file.name, 'models_3d/figura-exclusiva-1.3mf')
                self.assertEqual(pf.original_name, 'figura-exclusiva-1.3mf')

                self.assertTrue(os.path.exists(os.path.join(priv_dir, 'products/figura-exclusiva.jpg')))
                self.assertFalse(os.path.exists(os.path.join(priv_dir, 'products/DSC_9999.jpg')))
                self.assertTrue(os.path.exists(os.path.join(priv_dir, 'products/gallery/figura-exclusiva-1.jpg')))
                self.assertTrue(os.path.exists(os.path.join(media_dir, 'models_3d/figura-exclusiva-1.3mf')))

    def test_compressed_product_image_strips_exif_and_ai_metadata(self):
        import io
        import tempfile
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        png_meta = PngInfo()
        png_meta.add_text('parameters', 'prompt: 3d printed trophy, AI generated')
        png_meta.add_text('Software', 'ComfyUI')

        buf = io.BytesIO()
        Image.new('RGBA', (60, 60), color=(200, 100, 50, 255)).save(buf, format='PNG', pnginfo=png_meta)
        uploaded = SimpleUploadedFile('ai_render.png', buf.getvalue(), content_type='image/png')

        with tempfile.TemporaryDirectory() as media_dir, tempfile.TemporaryDirectory() as priv_dir:
            with override_settings(MEDIA_ROOT=media_dir, PRIVATE_MEDIA_ROOT=priv_dir):
                prod = Product.objects.create(
                    title='Copa Limpia',
                    description='Sin metadatos',
                    price=Decimal('15.00'),
                    main_image=uploaded,
                )
                with Image.open(prod.main_image.path) as saved_img:
                    self.assertEqual(len(saved_img.getexif()), 0)
                    self.assertNotIn('parameters', saved_img.info)
                    self.assertNotIn('Software', saved_img.info)
                    self.assertNotIn('exif', saved_img.info)



























