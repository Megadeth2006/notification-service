#!/usr/bin/env bash

set -Eeuo pipefail

# Project configuration
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Test infrastructure
POSTGRES_CONTAINER="notification-test-postgres"
POSTGRES_VOLUME="notification-test-postgres-data"

POSTGRES_USER="notifications_test"
POSTGRES_PASSWORD="notifications_test"
POSTGRES_DB="notifications_test"

POSTGRES_PORT="55432"

RABBITMQ_USER="notifications_test"
RABBITMQ_PASSWORD="notifications_test"

RABBITMQ_CONTAINER="notification-test-rabbitmq"
RABBITMQ_VOLUME="notification-test-rabbitmq-data"

RABBITMQ_PORT="5673"

TEST_DATABASE_URL="postgresql+asyncpg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:${POSTGRES_PORT}/${POSTGRES_DB}"
TEST_RABBITMQ_URL="amqp://${RABBITMQ_USER}:${RABBITMQ_PASSWORD}@127.0.0.1:${RABBITMQ_PORT}/"

# Output
info() {
    printf '\033[0;34m[INFO]\033[0m %s\n' "$1"
}

success() {
    printf '\033[0;32m[OK]\033[0m %s\n' "$1"
}

error() {
    printf '\033[0;31m[ERROR]\033[0m %s\n' "$1" >&2
}

usage() {
    cat <<EOF
Usage: ./scripts/test-local.sh [command]

Commands:
  all           Run lint, type checks and all tests (default)
  unit          Run unit tests without external services
  integration   Start test infrastructure and run all tests
  pre-commit    Run all pre-commit hooks
  lint          Run Ruff and mypy
  format        Format code with Ruff
  down          Stop and remove test containers (preserve volumes)
  clean         Remove test containers and their volumes
  status        Show test infrastructure status
  help          Show this help

Examples:
  ./scripts/test-local.sh
  ./scripts/test-local.sh unit
  ./scripts/test-local.sh integration
  ./scripts/test-local.sh lint
  ./scripts/test-local.sh down
EOF
}

# Dependencies
check_uv() {
    if ! command -v uv >/dev/null 2>&1; then
        error "uv is not installed"
        exit 1
    fi
}

check_docker() {
    if ! command -v docker >/dev/null 2>&1; then
        error "Docker is not installed"
        exit 1
    fi

    if ! docker info >/dev/null 2>&1; then
        error "Docker daemon is not running"
        exit 1
    fi
}

# Container management
container_exists() {
    docker container inspect "$1" >/dev/null 2>&1
}

wait_healthy() {
    local container="$1"
    local attempt
    local status

    info "Waiting for $container to become healthy..."

    for attempt in {1..45}; do
        status="$(docker inspect \
            --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
            "$container")"

        if [[ "$status" == "healthy" ]]; then
            success "$container is healthy"
            return 0
        fi

        if [[ "$status" == "unhealthy" || "$status" == "exited" ]]; then
            error "$container failed to start"
            docker logs "$container" >&2
            return 1
        fi

        sleep 2
    done

    error "Timeout waiting for $container"
    docker logs "$container" >&2
    return 1
}

start_postgres() {
    if container_exists "$POSTGRES_CONTAINER"; then
        info "PostgreSQL test container already exists"

        if [[ "$(docker inspect -f '{{.State.Running}}' "$POSTGRES_CONTAINER")" != "true" ]]; then
            docker start "$POSTGRES_CONTAINER" >/dev/null
        fi
    else
        info "Starting test PostgreSQL..."

        docker run -d \
            --name "$POSTGRES_CONTAINER" \
            --publish "127.0.0.1:${POSTGRES_PORT}:5432" \
            --env POSTGRES_USER="$POSTGRES_USER" \
            --env POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
            --env POSTGRES_DB="$POSTGRES_DB" \
            --mount "type=volume,source=${POSTGRES_VOLUME},target=/var/lib/postgresql/data" \
            --health-cmd "pg_isready -U ${POSTGRES_USER} -d ${POSTGRES_DB}" \
            --health-interval 5s \
            --health-timeout 3s \
            --health-retries 20 \
            postgres:16-alpine >/dev/null
    fi

    wait_healthy "$POSTGRES_CONTAINER"
}

start_rabbitmq() {
    if container_exists "$RABBITMQ_CONTAINER"; then
        info "RabbitMQ test container already exists"

        if [[ "$(docker inspect -f '{{.State.Running}}' "$RABBITMQ_CONTAINER")" != "true" ]]; then
            docker start "$RABBITMQ_CONTAINER" >/dev/null
        fi
    else
        info "Starting test RabbitMQ..."

        docker run -d \
            --name "$RABBITMQ_CONTAINER" \
            --publish "127.0.0.1:${RABBITMQ_PORT}:5672" \
            --publish "127.0.0.1:15672:15672" \
            --env RABBITMQ_DEFAULT_USER="$RABBITMQ_USER" \
            --env RABBITMQ_DEFAULT_PASS="$RABBITMQ_PASSWORD" \
            --mount "type=volume,source=${RABBITMQ_VOLUME},target=/var/lib/rabbitmq" \
            --health-cmd "rabbitmq-diagnostics -q ping" \
            --health-interval 10s \
            --health-timeout 5s \
            --health-retries 20 \
            --health-start-period 30s \
            rabbitmq:3.13-management-alpine >/dev/null
    fi

    wait_healthy "$RABBITMQ_CONTAINER"
}

start_infrastructure() {
    check_docker

    start_postgres
    start_rabbitmq

    success "Test infrastructure is ready"
}

# Quality checks
run_lint() {
    info "Running Ruff check..."
    uv run ruff check .

    info "Checking code formatting..."
    uv run ruff format --check .

    info "Running mypy..."
    uv run mypy

    success "All quality checks passed"
}

run_format() {
    uv run ruff format .
    success "Code formatted"
}

# Tests
run_unit_tests() {
    check_uv

    info "Running unit tests..."

    env -u TEST_DATABASE_URL -u TEST_RABBITMQ_URL \
        uv run pytest "$@"
}

run_integration_tests() {
    check_uv
    start_infrastructure

    info "Running tests with PostgreSQL and RabbitMQ..."

    TEST_DATABASE_URL="$TEST_DATABASE_URL" \
    TEST_RABBITMQ_URL="$TEST_RABBITMQ_URL" \
        uv run pytest "$@"
}

run_pre_commit() {
    check_uv

    info "Running pre-commit hooks..."
    uv run pre-commit run --all-files

    success "All pre-commit hooks passed"
}

run_all() {
    check_uv

    run_pre_commit
    run_lint
    run_integration_tests "$@"

    success "All checks and tests passed"
}

# Cleanup
stop_infrastructure() {
    check_docker

    info "Stopping test infrastructure..."

    docker rm -f "$POSTGRES_CONTAINER" "$RABBITMQ_CONTAINER" \
        >/dev/null 2>&1 || true

    success "Test containers removed. Volumes preserved."
}

clean_infrastructure() {
    stop_infrastructure

    info "Removing test volumes..."

    docker volume rm "$POSTGRES_VOLUME" "$RABBITMQ_VOLUME" \
        >/dev/null 2>&1 || true

    success "Test infrastructure and volumes removed"
}

show_status() {
    check_docker

    docker ps -a \
        --filter "name=${POSTGRES_CONTAINER}" \
        --filter "name=${RABBITMQ_CONTAINER}" \
        --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
}

# Entrypoint
COMMAND="${1:-all}"
shift || true

case "$COMMAND" in
    all)
        run_all "$@"
        ;;
    unit)
        run_unit_tests "$@"
        ;;
    integration)
        run_integration_tests "$@"
        ;;
    pre-commit)
        run_pre_commit
        ;;
    lint)
        check_uv
        run_lint
        ;;
    format)
        check_uv
        run_format
        ;;
    down)
        stop_infrastructure
        ;;
    clean)
        clean_infrastructure
        ;;
    status)
        show_status
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        error "Unknown command: $COMMAND"
        usage
        exit 1
        ;;
esac
