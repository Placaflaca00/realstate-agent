"""Demo tenant and fictional listings in real Paraguayan places. Safe to run again: it refreshes the demo rows.

Exact coordinates are only roughly placed for distance search; the public point is derived from them."""
import asyncio
import random

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent, Property, Tenant
from app.services.photos import register_local_photos
from app.services.public_location import refresh_public_location

DEMO_AGENT_EMAIL = "asesor.demo@inmobiliaria.local"

LISTINGS = [
    {"reference_code": "DEMO-001", "title": "Casa con vista al lago en San Bernardino", "operation": "venta", "property_type": "casa",
     "city": "San Bernardino", "location_reference": "A pocas cuadras de la costa del Lago Ypacaraí, San Bernardino",
     "latitude": -25.3105, "longitude": -57.2930, "price": 280_000, "currency": "USD",
     "bedrooms": 3, "bathrooms": 2, "built_area_m2": 210, "land_area_m2": 900, "amenities": ["piscina", "quincho", "muelle compartido"],
     "description": "Casa luminosa de una planta, con galería al fondo, quincho con parrilla y piscina. A pocas cuadras de la costa "
                    "del lago, con muelle compartido entre vecinos. Ideal para vivir todo el año o como casa de fin de semana."},
    {"reference_code": "DEMO-002", "title": "Quinta con salida al lago en Areguá", "operation": "venta", "property_type": "quinta",
     "city": "Areguá", "location_reference": "Camino a la costa del Lago Ypacaraí, Areguá",
     "latitude": -25.3050, "longitude": -57.3950, "price": 190_000, "currency": "USD",
     "bedrooms": 4, "bathrooms": 3, "built_area_m2": 260, "land_area_m2": 5000, "amenities": ["piscina", "árboles frutales", "galpón"],
     "description": "Quinta de media hectárea con mucho verde, árboles frutales y casa principal de 4 dormitorios. Galpón para "
                    "herramientas y espacio para huerta. A minutos del centro histórico de Areguá."},
    {"reference_code": "DEMO-003", "title": "Terreno urbano en Ypacaraí", "operation": "venta", "property_type": "terreno",
     "city": "Ypacaraí", "location_reference": "Zona urbana de Ypacaraí, sobre calle asfaltada",
     "latitude": -25.4040, "longitude": -57.2860, "price": 45_000, "currency": "USD", "land_area_m2": 1200, "amenities": [],
     "description": "Terreno plano de 1.200 m² con ANDE y agua corriente, sobre calle asfaltada. Apto para vivienda o dúplex. "
                    "Cerca de escuelas y comercios."},
    {"reference_code": "DEMO-004", "title": "Departamento de 3 dormitorios en Villa Morra", "operation": "venta", "property_type": "departamento",
     "city": "Asunción", "neighborhood": "Villa Morra", "location_reference": "Villa Morra, zona Shopping del Sol, Asunción",
     "latitude": -25.2890, "longitude": -57.5800, "price": 160_000, "currency": "USD",
     "bedrooms": 3, "bathrooms": 2, "built_area_m2": 120, "amenities": ["balcón", "gimnasio", "cochera", "seguridad 24 h"],
     "description": "Departamento en piso alto con balcón orientado al norte. Edificio con gimnasio, seguridad 24 horas y cochera "
                    "cubierta. A pasos de shoppings, restaurantes y oficinas."},
    {"reference_code": "DEMO-005", "title": "Casa con patio en Luque", "operation": "venta", "property_type": "casa",
     "city": "Luque", "location_reference": "Luque, a unos 10 minutos del aeropuerto",
     "latitude": -25.2700, "longitude": -57.4870, "price": 120_000, "currency": "USD",
     "bedrooms": 2, "bathrooms": 1, "built_area_m2": 110, "land_area_m2": 450, "amenities": ["patio", "cochera"],
     "description": "Casa de 2 dormitorios con patio amplio y cochera para dos autos. Barrio tranquilo, cerca de supermercados "
                    "y con salida rápida a la Autopista."},
    {"reference_code": "DEMO-006", "title": "Fracción de 15 ha sobre ruta en Caacupé", "operation": "venta", "property_type": "terreno",
     "city": "Caacupé", "location_reference": "Sobre Ruta PY02, zona Caacupé, Cordillera",
     "latitude": -25.3870, "longitude": -57.1500, "price": 225_000, "currency": "USD", "land_area_m2": 150_000,
     "amenities": ["frente a ruta", "arroyo"],
     "description": "Fracción de 15 hectáreas con frente sobre Ruta PY02, terreno ondulado con monte y un arroyo en el fondo. "
                    "Apta para loteamiento, emprendimiento turístico o producción."},
    {"reference_code": "DEMO-007", "title": "Casa a pasos de la Costanera de Encarnación", "operation": "venta", "property_type": "casa",
     "city": "Encarnación", "location_reference": "A pocas cuadras de la Costanera, Encarnación",
     "latitude": -27.3290, "longitude": -55.8700, "price": 210_000, "currency": "USD",
     "bedrooms": 3, "bathrooms": 3, "built_area_m2": 190, "land_area_m2": 480, "amenities": ["piscina", "quincho"],
     "description": "Casa de dos plantas con suite, quincho y piscina, cerca de la Costanera y de las playas de la ciudad. "
                    "Excelente opción para vivir o para alquiler temporario en verano."},
    {"reference_code": "DEMO-008", "title": "Departamento amoblado en Carmelitas", "operation": "alquiler", "property_type": "departamento",
     "city": "Asunción", "neighborhood": "Carmelitas", "location_reference": "Carmelitas, cerca de Av. España, Asunción",
     "latitude": -25.2840, "longitude": -57.5700, "price": 6_500_000, "currency": "PYG",
     "bedrooms": 2, "bathrooms": 2, "built_area_m2": 85, "furnished": True, "amenities": ["amoblado", "piscina", "cochera"],
     "description": "Departamento amoblado y equipado de 2 dormitorios, listo para entrar. Edificio con piscina y cochera. "
                    "Expensas incluidas en el precio."},
    {"reference_code": "DEMO-009", "title": "Terreno comercial sobre Supercarretera en Hernandarias", "operation": "venta", "property_type": "terreno",
     "city": "Hernandarias", "location_reference": "Sobre Supercarretera, Hernandarias, Alto Paraná",
     "latitude": -25.4050, "longitude": -54.6400, "price": 350_000, "currency": "USD", "land_area_m2": 10_000,
     "amenities": ["frente a ruta", "uso comercial"],
     "description": "Terreno de 1 hectárea con frente sobre la Supercarretera, ideal para depósito, estación de servicio o "
                    "centro comercial. Zona de alto tránsito y crecimiento."},
    {"reference_code": "DEMO-010", "title": "Dúplex cerca del campus de la UNA en San Lorenzo", "operation": "venta", "property_type": "duplex",
     "city": "San Lorenzo", "location_reference": "A pocas cuadras del campus de la UNA, San Lorenzo",
     "latitude": -25.3350, "longitude": -57.5150, "price": 95_000, "currency": "USD",
     "bedrooms": 2, "bathrooms": 2, "built_area_m2": 95, "land_area_m2": 200, "amenities": ["patio", "cochera"],
     "description": "Dúplex a estrenar con 2 dormitorios en suite, patio y cochera. Muy buena opción para inversión con "
                    "alquiler a estudiantes o para primera vivienda."},
]


async def main() -> None:
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        if tenant is None:
            tenant = Tenant(slug=settings.default_tenant_slug, name=settings.agency_name)
            session.add(tenant)
            await session.flush()
        agent = await session.scalar(select(Agent).where(Agent.tenant_id == tenant.id, Agent.email == DEMO_AGENT_EMAIL))
        if agent is None:
            agent = Agent(tenant_id=tenant.id, email=DEMO_AGENT_EMAIL, name="Asesor Demo")
            session.add(agent)
        agent.calendar_id = settings.google_calendar_id or None
        agent.telegram_user_id = settings.demo_agent_telegram_id or None
        await session.flush()
        for listing in LISTINGS:
            prop = await session.scalar(select(Property).where(Property.tenant_id == tenant.id,
                                                               Property.reference_code == listing["reference_code"]))
            if prop is None:
                prop = Property(tenant_id=tenant.id, slug=listing["reference_code"].lower())
                session.add(prop)
            prop.neighborhood = None
            prop.furnished = None
            for field, value in listing.items():
                setattr(prop, field, value)
            prop.status, prop.location_source, prop.show_exact_address = "disponible", "import", False
            prop.listing_agent_id = agent.id
            refresh_public_location(prop, random.Random(listing["reference_code"]))
        await session.flush()
        photos = await register_local_photos(session, tenant.id)
        await session.commit()
    print(f"Demo data ready for tenant '{settings.default_tenant_slug}' ({len(LISTINGS)} listings, {photos} photos)")


if __name__ == "__main__":
    asyncio.run(main())
