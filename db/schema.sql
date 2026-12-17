-- FinServe AI synthetic enterprise data. All names, figures, fees and policies are fictional.
-- Applied idempotently by `python -m db.init`.

create table if not exists customers (
    id              text primary key,
    display_name    text not null,
    email_masked    text not null,
    phone_masked    text not null,
    city            text not null,
    created_at      timestamptz not null default now()
);

create table if not exists products (
    id              text primary key,
    customer_id     text not null references customers(id),
    product_type    text not null check (product_type in ('personal_loan', 'credit_card')),
    display_label   text not null,
    status          text not null default 'active'
);
create index if not exists products_customer_idx on products(customer_id);

create table if not exists loans (
    product_id              text primary key references products(id),
    principal               numeric(14,2) not null,
    outstanding_principal   numeric(14,2) not null,
    annual_rate             numeric(7,4) not null,          -- percent, e.g. 12.5000
    rate_type               text not null check (rate_type in ('floating', 'fixed')),
    tenure_months           int not null,
    remaining_months        int not null,
    emi                     numeric(12,2) not null,
    disbursed_on            date not null,
    next_due_date           date not null,
    schedule_version        int not null,
    snapshot_as_of          date not null
);

create table if not exists loan_events (
    id              text primary key,
    product_id      text not null references products(id),
    event_type      text not null,                          -- rate_reset, prepayment, ...
    effective_date  date not null,
    old_rate        numeric(7,4),
    new_rate        numeric(7,4),
    old_emi         numeric(12,2),
    new_emi         numeric(12,2),
    old_schedule_version int,
    new_schedule_version int,
    reason          text not null,
    policy_id       text
);

create table if not exists installments (
    product_id          text not null references products(id),
    schedule_version    int not null,
    installment_no      int not null,
    due_date            date not null,
    emi                 numeric(12,2) not null,
    principal_component numeric(12,2) not null,
    interest_component  numeric(12,2) not null,
    closing_balance     numeric(14,2) not null,
    primary key (product_id, schedule_version, installment_no)
);

create table if not exists payments (
    id              text primary key,
    customer_id     text not null references customers(id),
    product_id      text not null references products(id),
    due_date        date not null,
    attempted_at    timestamptz not null,
    amount          numeric(12,2) not null,
    status          text not null check (status in ('success', 'failed', 'pending')),
    reason_code     text,
    reason_text     text,
    channel         text not null,
    retry_of        text references payments(id)
);
create index if not exists payments_customer_idx on payments(customer_id, attempted_at desc);

create table if not exists cards (
    product_id          text primary key references products(id),
    credit_limit        numeric(12,2) not null,
    current_balance     numeric(12,2) not null,
    statement_balance   numeric(12,2) not null,
    payment_due_date    date not null,
    snapshot_as_of      date not null
);

create table if not exists card_transactions (
    id              text primary key,
    customer_id     text not null references customers(id),
    product_id      text not null references products(id),
    posted_at       timestamptz not null,
    merchant        text not null,
    category        text not null,
    amount          numeric(12,2) not null,
    status          text not null check (status in ('posted', 'pending', 'reversed'))
);
create index if not exists card_tx_customer_idx on card_transactions(customer_id, posted_at desc);

create table if not exists policies (
    id              text not null,
    version         int not null,
    product_type    text not null,
    rate_type       text,                                   -- null = applies to all
    section         text not null,
    title           text not null,
    clause          text not null,
    rule_params     jsonb not null default '{}'::jsonb,
    valid_from      date not null,
    valid_to        date,
    tsv             tsvector generated always as (to_tsvector('english', title || ' ' || clause)) stored,
    primary key (id, version)
);
create index if not exists policies_tsv_idx on policies using gin(tsv);

create table if not exists sessions (
    id              text primary key,
    customer_id     text not null references customers(id),
    profile         text not null,
    room_name       text not null unique,
    selected_refs   jsonb not null default '{}'::jsonb,
    pending         jsonb,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

create table if not exists turns (
    id              text primary key,
    session_id      text not null references sessions(id),
    channel         text not null,
    status          text not null,
    started_at      timestamptz not null default now(),
    ended_at        timestamptz
);

create table if not exists proposals (
    id                  text primary key,
    customer_id         text not null references customers(id),
    session_id          text not null references sessions(id),
    product_id          text not null references products(id),
    subject_type        text not null check (subject_type in ('loan_payment', 'card_transaction')),
    subject_id          text not null,
    reason              text not null,
    amount              numeric(12,2) not null,
    status              text not null check (status in ('pending', 'confirmed', 'cancelled', 'expired', 'submitted')),
    idempotency_key     text not null unique,
    decision_source     text,
    decided_at          timestamptz,
    expires_at          timestamptz not null,
    created_at          timestamptz not null default now()
);

create table if not exists service_requests (
    id                  text primary key,
    customer_id         text not null references customers(id),
    proposal_id         text not null unique references proposals(id),
    request_type        text not null,
    product_id          text not null references products(id),
    subject_type        text not null,
    subject_id          text not null,
    amount              numeric(12,2) not null,
    status              text not null,
    idempotency_key     text not null,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now(),
    unique (customer_id, idempotency_key)
);
-- Escalation (added after the first release). `create table if not exists` never alters an
-- existing table, so the columns are added idempotently here and apply to old volumes too.
alter table service_requests add column if not exists escalated_at timestamptz;
alter table service_requests add column if not exists escalation_reason text;
