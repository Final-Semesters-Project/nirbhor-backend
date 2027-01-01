# Nirbhor Backend

Backend service for Nirbhor, built with FastAPI and PostgreSQL/PostGIS.

## About the project
Nirbhor is a hyper-local skill marketplace that connects people who need a service with informal and skilled workers such as plumbers, electricians, maids, day labourers, drivers etc in urban Bangladesh. Instead of forcing the deal into an app, it is a trust layer around the phone call: seekers find nearby workers on a map, ranked by distance, rating, verification and recent activity, and a worker's number is revealed only after "Request to Call". The platform also has an urgent "Need it NOW" broadcast where the first worker to accept wins, NID verification with badges, two-way reviews with AI-generated Bangla and English summaries, and an admin dashboard for verification, moderation and analytics. It is available in Bangla and English. Built by a team of three(Md Shahriar Hossain Alvi, Mymunah Khanom Oishee and Riaj Uddin Eusouf): a Flutter mobile app, two Next.js web apps (provider registration and admin dashboard) and a FastAPI backend with PostgreSQL and PostGIS. **I designed and built the backend and database.**

App Intro Video: https://youtube.com/shorts/MwCYEfv190g

## Development setup

### 1. Create a Python virtual environment

On Linux:

```bash
python3 -m venv .venv
```

If `pip install` fails after activating the environment with an error such as
`externally-managed-environments`, recreate the virtual environment:

1. Remove the corrupted virtual environment:

   ```bash
   rm -rf .venv
   ```

2. Update the package index and install the Python virtual-environment packages:

   ```bash
   sudo apt update
   sudo apt install python3-venv python3-full
   ```

3. Create the virtual environment again:

   ```bash
   python3 -m venv .venv
   ```

4. Activate it using the instructions below.
5. Verify that `pip` points to the environment using `which pip`.

### 2. Activate the virtual environment

```bash
# Linux
source .venv/bin/activate

# Windows Command Prompt
.venv\Scripts\activate

# Git Bash
source .venv/Scripts/activate
```

### 3. Install Python dependencies

```bash
pip install -r requirements.txt
```

To update `requirements.txt` with the packages installed in the active
environment:

```bash
pip freeze > requirements.txt
```

### 4. Configure environment variables and Firebase

Add the required environment variables to a `.env` file. You can use
`.env.example` as a reference. Add the Firebase credentials to
`serviceAccountKey.json`.

Keep credentials and other secrets private; do not commit them to the
repository.

## Run the development server with Docker

With Docker and the Docker Compose plugin installed, start the development
services from the repository root:

```bash
docker compose -f docker-compose.dev.yml up --build
```

The development Compose setup starts the backend, PostgreSQL/PostGIS database,
and pgAdmin. The backend is available at `http://localhost:8000`.

## Database migrations

Generate an Alembic migration from model changes:

```bash
docker exec -it nirbhor_backend_dev alembic revision --autogenerate -m "message"
```

Apply pending migrations:

```bash
docker exec -it nirbhor_backend_dev alembic upgrade head
```

## Stop the containers

Stop the services while keeping the database data:

```bash
docker compose -f docker-compose.dev.yml down
```

You can also stop the running services with `Ctrl+C`.

Stop the services and delete the database volume and its data:

```bash
docker compose -f docker-compose.dev.yml down -v
```

## Packages and libraries

The project uses the following packages and libraries:

1. FastAPI for the API.
2. SQLAlchemy with asyncio for asynchronous database access.
3. Asyncpg as the asynchronous PostgreSQL driver.
4. Psycopg2 as the synchronous PostgreSQL driver used by Alembic migrations.
5. GeoAlchemy2 for spatial database support.
6. Alembic for database migrations.
7. `firebase-admin` for Firebase Cloud Messaging (FCM).
8. APScheduler for scheduled jobs.
9. Passlib with bcrypt and Argon2 for password hashing.
10. `python-jose[cryptography]` for JWT tokens.
11. Cloudinary for image storage.
12. Loguru for logging.
13. Cachetools for TTL caching.
14. AI using api keys to generate review summaries.
15. PostgreSQL as the database.
16. PostGIS to store and calculate location data and distances.
17. Docker to containerize the backend (+database on local machine. In production only the server runs in docker)

See [`requirements.txt`](requirements.txt) for the dependency versions currently
used by the project.
