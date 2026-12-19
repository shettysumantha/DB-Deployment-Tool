\getenv app_password POSTGRES_APP_PASSWORD
\getenv deploy_password POSTGRES_DEPLOY_PASSWORD

\connect postgres

SELECT 'CREATE DATABASE development_db'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'development_db')
\gexec
SELECT 'CREATE DATABASE testing_db'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'testing_db')
\gexec
SELECT 'CREATE DATABASE deployment_db'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'deployment_db')
\gexec

SELECT format('CREATE ROLE deployment_app LOGIN PASSWORD %L', :'app_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'deployment_app')
\gexec
ALTER ROLE deployment_app LOGIN PASSWORD :'app_password';

SELECT format('CREATE ROLE deployment_operator LOGIN PASSWORD %L', :'deploy_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'deployment_operator')
\gexec
ALTER ROLE deployment_operator LOGIN PASSWORD :'deploy_password';

GRANT CONNECT ON DATABASE development_db, testing_db, deployment_db, docker_installation_db
    TO deployment_app, deployment_operator;

\connect development_db
GRANT USAGE ON SCHEMA public TO deployment_app;
GRANT USAGE, CREATE ON SCHEMA public TO deployment_operator;

\connect testing_db
GRANT USAGE ON SCHEMA public TO deployment_app;
GRANT USAGE, CREATE ON SCHEMA public TO deployment_operator;

\connect deployment_db
GRANT USAGE ON SCHEMA public TO deployment_app;
GRANT USAGE, CREATE ON SCHEMA public TO deployment_operator;

\connect docker_installation_db

CREATE TABLE IF NOT EXISTS tbl_installation_master (
    installation_id BIGSERIAL PRIMARY KEY,
    installation_name VARCHAR(150),
    machine_name VARCHAR(150),
    operating_system VARCHAR(150),
    installation_type VARCHAR(50),
    docker_version VARCHAR(100),
    postgres_version VARCHAR(50),
    installation_status VARCHAR(30),
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tbl_installation_steps (
    step_id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT REFERENCES tbl_installation_master(installation_id),
    step_number INT,
    step_name VARCHAR(200),
    step_description TEXT,
    command_executed TEXT,
    execution_status VARCHAR(30),
    execution_output TEXT,
    error_message TEXT,
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tbl_installation_config (
    config_id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT REFERENCES tbl_installation_master(installation_id),
    config_key VARCHAR(150),
    config_value TEXT,
    is_sensitive BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

GRANT USAGE ON SCHEMA public TO deployment_app;
GRANT USAGE, CREATE ON SCHEMA public TO deployment_operator;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO deployment_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO deployment_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO deployment_operator;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO deployment_operator;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO deployment_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO deployment_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT ALL PRIVILEGES ON TABLES TO deployment_operator;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT ALL PRIVILEGES ON SEQUENCES TO deployment_operator;
