# vaquita — Backend

Backend de [vaquita](https://vaquita.up.railway.app), una app de finanzas personales con IA integrada. Los usuarios describen transacciones en lenguaje natural a través de un chat, y el agente interpreta la información, arma un borrador y lo devuelve para confirmar antes de persistirlo.

---

## ¿Qué hace?

- **Chat financiero con IA** — registrá gastos, ingresos y transferencias escribiendo o mandando un audio
- **Consultas sobre tus datos** — preguntá por totales, promedios o rankings de tus gastos e ingresos; el agente arma una consulta estructurada y Python la ejecuta sobre tus movimientos
- **Agente LangGraph** — un nodo LLM interpreta el último mensaje y un paso determinístico resuelve el borrador contra las cuentas y categorías reales del usuario
- **Cálculos determinísticos** — toda la aritmética y lógica de negocio se ejecuta en Python/SQL, no en el LLM; el modelo nunca escribe SQL
- **BYOK (Bring Your Own Key)** — soporte para Groq y Google AI Studio; si el usuario carga su propia API key, se usa en lugar de la del servidor
- **Rate limiting** — límite diario de uso gratuito por tipo de uso: chat y transcripción de audio mantienen cuotas separadas

### Flujo del agente

`parse` interpreta únicamente el último mensaje y devuelve un parche estructurado usando códigos cortos por request para cuentas y categorías. Según el `kind` del parche, el grafo deriva a `resolve` (transacciones), `run_query` (consultas sobre datos) o una respuesta conversacional. `resolve` combina el parche con el `pending_draft`, valida y resuelve IDs, infiere la cuenta usada recientemente cuando corresponde y devuelve un `draft` o una `clarification`. `run_query` recibe un `QuerySpec` estructurado, resuelve los filtros y ejecuta una agregación siempre acotada al usuario autenticado: nunca hay SQL generado por el LLM. Las consultas consideran solo movimientos con `affects_balance`, excluyen transferencias y no mezclan monedas. Los períodos relativos ("este mes", "el mes pasado", etc.) se calculan con la fecha de Argentina (`America/Argentina/Buenos_Aires`); las consultas sin límite de fecha usan `all_time`. Las consultas de categorías distinguen las usadas (más o menos usadas) de las nunca usadas: estas últimas parten de las categorías del usuario y usan un `LEFT JOIN` contra los movimientos filtrados, así aparecen también las que no tienen ninguno.

El frontend conserva el borrador parcial entre turnos mediante `pending_draft`; el servidor no mantiene estado conversacional. Las consultas son de un solo turno y no modifican el borrador pendiente.

La respuesta `draft` no escribe en la base de datos: el frontend la muestra y crea la transacción cuando el usuario confirma.

---

## Stack

| Capa | Tecnología |
|---|---|
| Lenguaje | Python 3.12 |
| Gestor de paquetes | uv |
| Framework web | FastAPI |
| Base de datos | PostgreSQL |
| ORM | SQLAlchemy (async) + asyncpg |
| Migraciones | Alembic |
| Orquestación de IA | LangChain + LangGraph |
| LLM | Gemini / Groq (configurable por usuario) |
| Transcripción de audio | Whisper vía Groq / Gemini |
| Auth | PyJWT (JWT) + Google OAuth + email y contraseña |
| Linting / formato | Ruff |
| Tests | pytest + pytest-asyncio |

---

## Cómo ejecutar

### Requisitos

- Python 3.12+
- PostgreSQL
- [uv](https://docs.astral.sh/uv/)

### Setup

```bash
# Instalar dependencias
uv sync

# Configurar variables de entorno
cp .env.example .env
# Completar los valores en .env (las cuatro variables de modelos son obligatorias y no tienen valor por defecto)

# Aplicar migraciones
uv run alembic upgrade head

# Iniciar servidor de desarrollo
uv run fastapi dev
```

### Con Docker

```bash
docker compose up
```

### Autenticación por email

Además de Google, la API permite registrarse e iniciar sesión con email y contraseña. Los registros nuevos deben verificar su email; también se pueden recuperar contraseñas mediante un link de un solo uso.

Para habilitar el envío de emails configurá `BREVO_API_KEY`, `MAIL_FROM_EMAIL` y opcionalmente `MAIL_FROM_NAME`. `FRONTEND_URL` se usa para construir los links de verificación y recuperación. Sin `BREVO_API_KEY`, los emails se registran en el log para desarrollo local.

---

## Recordatorios y emails diarios

Los usuarios pueden activar desde Configuración dos preferencias independientes, desactivadas por defecto: emails de recordatorios y emails de vencimientos de tarjetas. Solo se envían a usuarios con el email verificado y únicamente el día del vencimiento, alrededor de las 8:00 (hora de Argentina).

El job diario genera las notificaciones pendientes de cada usuario y arma un único email con los vencimientos del día:

```bash
# Ejecutar el envío real
uv run python -m app.jobs.daily_notifications

# Calcular sin enviar ni escribir nada
uv run python -m app.jobs.daily_notifications --dry-run

# Restringir a un solo usuario
uv run python -m app.jobs.daily_notifications --only-email persona@example.com
```

`--dry-run` no ejecuta la generación de notificaciones, no envía emails y no escribe en la base de datos: solo calcula el resumen con las notificaciones pendientes ya existentes. El job imprime en stdout un resumen con cantidades (procesados, enviados, omitidos por motivo y fallidos), sin nombres, emails, títulos ni montos.

En producción, el servicio de cron de Railway ejecuta `uv run python -m app.jobs.daily_notifications` con la expresión `0 11 * * *` (UTC), equivalente a las 08:00 en Argentina. El job es idempotente: la tabla `email_digests` guarda un registro por usuario y fecha, y solo se inserta después de un envío exitoso.

---

## Migraciones

```bash
# Crear una nueva migración
uv run alembic revision --autogenerate -m "descripción"

# Aplicar migraciones
uv run alembic upgrade head

# Revertir la última migración
uv run alembic downgrade -1
```

---

## Tests

```bash
uv run pytest -v
```

---

## Licencia

MIT