# Class XI Result Manager (web)

## Run on your computer
1. Make sure MySQL (service MySQL267) is running. Password: root
2. Open Command Prompt in this folder and run:
       pip install Flask SQLAlchemy mysql-connector-python
       python app.py
3. Open http://127.0.0.1:5000  - log in with  manish / root

The app creates a new database called `result_web` by itself.

## Settings (environment variables)
- DATABASE_URL    database to use (default: local MySQL root/root, database result_web)
- ADMIN_USERNAME  login name (default: manish)
- ADMIN_PASSWORD  login password (default locally: root - REQUIRED when deployed)
- SECRET_KEY      any long random text (REQUIRED when deployed)
