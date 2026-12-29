import {
  bucket,
  defineRailway,
  github,
  postgres,
  preserve,
  project,
  redis,
  ref,
  service,
} from "railway/iac";

/**
 * JorSho (جورشو) on Railway — full production stack from one GitHub repo:
 * bot (webhook) + worker + web admin panel + PostgreSQL + Redis + S3 bucket.
 *
 * Before the first `railway config apply`, create these *shared* variables
 * on the Railway project (Project Settings -> Shared Variables). They are
 * referenced (never copied) by every service, so the encryption key and the
 * blind-index pepper stay identical across processes:
 *   BOT_TOKEN, FIELD_ENCRYPTION_KEK, BLIND_INDEX_PEPPER,
 *   ADMIN_OWNER_TELEGRAM_IDS
 *
 * Generated public domains are intentionally not declared here: after apply,
 * open the bot and admin services -> Settings -> Networking -> Generate
 * Domain, then set WEBHOOK_URL on the bot service and /setdomain on the
 * admin domain in BotFather. See docs/RAILWAY.md for the full walkthrough.
 *
 * Migrations: every service starts via scripts/deploy/run_paas_service.py,
 * which runs `alembic upgrade head` under a PostgreSQL advisory lock before
 * exec-ing the real process, so the three services cannot race migrations.
 */
export default defineRailway((ctx) => {
  const db = postgres("Postgres");
  const cache = redis("Redis");
  // One bucket for photos/evidence/media: object keys are uuid-based and
  // kind-prefixed, so they cannot collide across the three logical kinds.
  const storage = bucket("storage", { region: "ams" });

  const repo = () => github("Masoumiofficial/jor", { branch: "main" });
  const build = { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" } as const;

  const sharedEnv = {
    APP_ENV: "production",
    DATABASE_URL: db.env.DATABASE_URL,
    REDIS_URL: cache.env.REDIS_URL,
    BOT_TOKEN: ctx.shared.BOT_TOKEN,
    FIELD_ENCRYPTION_KEK: ctx.shared.FIELD_ENCRYPTION_KEK,
    BLIND_INDEX_PEPPER: ctx.shared.BLIND_INDEX_PEPPER,
    ADMIN_OWNER_TELEGRAM_IDS: ctx.shared.ADMIN_OWNER_TELEGRAM_IDS,
    BOT_USERNAME: "JorShoBot",
    STORAGE_PROVIDER: "s3",
    S3_ENDPOINT_URL: ref(storage, "ENDPOINT"),
    S3_REGION: ref(storage, "REGION"),
    S3_ACCESS_KEY_ID: ref(storage, "ACCESS_KEY_ID"),
    S3_SECRET_ACCESS_KEY: ref(storage, "SECRET_ACCESS_KEY"),
    S3_BUCKET_PHOTOS: ref(storage, "BUCKET"),
    S3_BUCKET_EVIDENCE: ref(storage, "BUCKET"),
    S3_BUCKET_MEDIA: ref(storage, "BUCKET"),
  };

  const bot = service("bot", {
    source: repo(),
    build,
    deploy: {
      startCommand: "python scripts/deploy/run_paas_service.py bot",
      healthcheckPath: "/healthz",
      healthcheckTimeout: 180,
    },
    env: {
      ...sharedEnv,
      BOT_MODE: "webhook",
      USE_REDIS_FSM: "true",
      // Set in the Railway dashboard after generating the bot domain;
      // preserve() keeps the dashboard values on later IaC applies.
      WEBHOOK_SECRET: preserve(),
      WEBHOOK_URL: preserve(),
    },
  });

  const admin = service("admin", {
    source: repo(),
    build,
    deploy: {
      startCommand: "python scripts/deploy/run_paas_service.py admin",
      healthcheckPath: "/admin/healthz",
      healthcheckTimeout: 180,
    },
    env: {
      ...sharedEnv,
    },
  });

  const worker = service("worker", {
    source: repo(),
    build,
    deploy: {
      startCommand: "python scripts/deploy/run_paas_service.py worker",
    },
    env: {
      ...sharedEnv,
    },
  });

  return project(ctx.projectName ?? "jorsho", {
    variables: {
      ignore: ["RAILWAY_*", "PORT"],
    },
    resources: [db, cache, storage, bot, admin, worker],
  });
});
