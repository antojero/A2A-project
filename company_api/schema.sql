-- Company database: 20 business tables + 1 system table (idempotency_keys).
-- Every relationship is a FOREIGN KEY; rules that span rows are TRIGGERS.
-- SQLite now; the same design maps 1:1 to PostgreSQL (see README).

PRAGMA foreign_keys = ON;

-- ===== Catalog & stock =====
CREATE TABLE IF NOT EXISTS categories (                              -- 1
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL UNIQUE,
  parent_id  INTEGER REFERENCES categories(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS suppliers (                               -- 2
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  email      TEXT NOT NULL UNIQUE,
  phone      TEXT,
  country    TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS warehouses (                              -- 3
  id    INTEGER PRIMARY KEY,
  code  TEXT NOT NULL UNIQUE,
  name  TEXT NOT NULL,
  city  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (                                -- 4
  id          INTEGER PRIMARY KEY,
  sku         TEXT NOT NULL UNIQUE,
  name        TEXT NOT NULL,
  category_id INTEGER NOT NULL REFERENCES categories(id),
  supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  price       NUMERIC NOT NULL CHECK (price >= 0),
  cost        NUMERIC NOT NULL CHECK (cost >= 0),
  active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS inventory (                               -- 5
  id            INTEGER PRIMARY KEY,
  product_id    INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  warehouse_id  INTEGER NOT NULL REFERENCES warehouses(id),
  qty           INTEGER NOT NULL DEFAULT 0 CHECK (qty >= 0),
  reorder_level INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
  UNIQUE (product_id, warehouse_id)
);

-- ===== People =====
CREATE TABLE IF NOT EXISTS employees (                               -- 6
  id     INTEGER PRIMARY KEY,
  name   TEXT NOT NULL,
  email  TEXT NOT NULL UNIQUE,
  role   TEXT NOT NULL CHECK (role IN ('admin','finance','support','warehouse','sales')),
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS customers (                               -- 7
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  email      TEXT NOT NULL UNIQUE,
  phone      TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS addresses (                               -- 8
  id          INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  type        TEXT NOT NULL CHECK (type IN ('billing','shipping')),
  line1       TEXT NOT NULL,
  city        TEXT NOT NULL,
  postal_code TEXT NOT NULL,
  country     TEXT NOT NULL
);

-- ===== Sales =====
CREATE TABLE IF NOT EXISTS coupons (                                 -- 9
  id          INTEGER PRIMARY KEY,
  code        TEXT NOT NULL UNIQUE,
  percent_off NUMERIC NOT NULL CHECK (percent_off > 0 AND percent_off <= 100),
  valid_until TEXT,
  active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS orders (                                  -- 10
  id                  INTEGER PRIMARY KEY,
  customer_id         INTEGER NOT NULL REFERENCES customers(id),
  shipping_address_id INTEGER REFERENCES addresses(id),
  coupon_id           INTEGER REFERENCES coupons(id),
  status              TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending','paid','shipped','delivered','cancelled','returned')),
  total               NUMERIC NOT NULL DEFAULT 0 CHECK (total >= 0),
  created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS order_items (                             -- 11
  id         INTEGER PRIMARY KEY,
  order_id   INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  product_id INTEGER NOT NULL REFERENCES products(id),
  qty        INTEGER NOT NULL CHECK (qty > 0),
  unit_price NUMERIC NOT NULL CHECK (unit_price >= 0)
);

-- ===== Money =====
CREATE TABLE IF NOT EXISTS payment_gateways (                        -- 12
  id   INTEGER PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (                                -- 13
  id             INTEGER PRIMARY KEY,
  order_id       INTEGER NOT NULL REFERENCES orders(id),
  gateway_id     INTEGER NOT NULL REFERENCES payment_gateways(id),
  amount         NUMERIC NOT NULL CHECK (amount > 0),
  currency       TEXT NOT NULL DEFAULT 'INR' CHECK (length(currency) = 3),
  card_brand     TEXT,
  card_last4     TEXT CHECK (card_last4 IS NULL OR length(card_last4) = 4),  -- never store full card numbers
  gateway_txn_id TEXT UNIQUE,
  status         TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','authorized','captured','failed','refunded','partially_refunded')),
  created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS refunds (                                 -- 14
  id          INTEGER PRIMARY KEY,
  payment_id  INTEGER NOT NULL REFERENCES payments(id),
  amount      NUMERIC NOT NULL CHECK (amount > 0),
  reason      TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','processed','rejected')),
  approved_by TEXT,
  created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS invoices (                                -- 15
  id        INTEGER PRIMARY KEY,
  order_id  INTEGER NOT NULL UNIQUE REFERENCES orders(id),
  number    TEXT NOT NULL UNIQUE,
  amount    NUMERIC NOT NULL CHECK (amount >= 0),
  tax       NUMERIC NOT NULL DEFAULT 0 CHECK (tax >= 0),
  status    TEXT NOT NULL DEFAULT 'issued' CHECK (status IN ('draft','issued','paid','void')),
  issued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ===== Fulfilment =====
CREATE TABLE IF NOT EXISTS shipments (                               -- 16
  id              INTEGER PRIMARY KEY,
  order_id        INTEGER NOT NULL REFERENCES orders(id),
  warehouse_id    INTEGER NOT NULL REFERENCES warehouses(id),
  carrier         TEXT NOT NULL,
  tracking_number TEXT UNIQUE,
  status          TEXT NOT NULL DEFAULT 'preparing' CHECK (status IN ('preparing','in_transit','delivered','failed')),
  shipped_at      TEXT,
  delivered_at    TEXT
);

CREATE TABLE IF NOT EXISTS returns (                                 -- 17
  id            INTEGER PRIMARY KEY,
  order_item_id INTEGER NOT NULL REFERENCES order_items(id),
  qty           INTEGER NOT NULL CHECK (qty > 0),
  reason        TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'requested'
                CHECK (status IN ('requested','approved','received','rejected','refunded')),
  created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ===== Purchasing =====
CREATE TABLE IF NOT EXISTS purchase_orders (                         -- 18
  id           INTEGER PRIMARY KEY,
  supplier_id  INTEGER NOT NULL REFERENCES suppliers(id),
  warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
  status       TEXT NOT NULL DEFAULT 'submitted'
               CHECK (status IN ('draft','submitted','confirmed','received','cancelled')),
  created_by   TEXT,
  created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS purchase_order_items (                    -- 19
  id                INTEGER PRIMARY KEY,
  purchase_order_id INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
  product_id        INTEGER NOT NULL REFERENCES products(id),
  qty               INTEGER NOT NULL CHECK (qty > 0),
  unit_cost         NUMERIC NOT NULL CHECK (unit_cost >= 0)
);

-- ===== Support =====
CREATE TABLE IF NOT EXISTS support_tickets (                         -- 20
  id          INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  order_id    INTEGER REFERENCES orders(id),
  assigned_to INTEGER REFERENCES employees(id),
  subject     TEXT NOT NULL,
  body        TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','pending','resolved','closed')),
  priority    TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','urgent')),
  created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ===== System =====
CREATE TABLE IF NOT EXISTS idempotency_keys (
  key        TEXT PRIMARY KEY,           -- "<acting agent>:<client key>"
  response   TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ===== Indexes on every foreign key =====
CREATE INDEX IF NOT EXISTS ix_categories_parent   ON categories(parent_id);
CREATE INDEX IF NOT EXISTS ix_products_category   ON products(category_id);
CREATE INDEX IF NOT EXISTS ix_products_supplier   ON products(supplier_id);
CREATE INDEX IF NOT EXISTS ix_inventory_warehouse ON inventory(warehouse_id);
CREATE INDEX IF NOT EXISTS ix_addresses_customer  ON addresses(customer_id);
CREATE INDEX IF NOT EXISTS ix_orders_customer     ON orders(customer_id);
CREATE INDEX IF NOT EXISTS ix_orders_address      ON orders(shipping_address_id);
CREATE INDEX IF NOT EXISTS ix_orders_coupon       ON orders(coupon_id);
CREATE INDEX IF NOT EXISTS ix_order_items_order   ON order_items(order_id);
CREATE INDEX IF NOT EXISTS ix_order_items_product ON order_items(product_id);
CREATE INDEX IF NOT EXISTS ix_payments_order      ON payments(order_id);
CREATE INDEX IF NOT EXISTS ix_payments_gateway    ON payments(gateway_id);
CREATE INDEX IF NOT EXISTS ix_refunds_payment     ON refunds(payment_id);
CREATE INDEX IF NOT EXISTS ix_shipments_order     ON shipments(order_id);
CREATE INDEX IF NOT EXISTS ix_shipments_warehouse ON shipments(warehouse_id);
CREATE INDEX IF NOT EXISTS ix_returns_item        ON returns(order_item_id);
CREATE INDEX IF NOT EXISTS ix_po_supplier         ON purchase_orders(supplier_id);
CREATE INDEX IF NOT EXISTS ix_po_warehouse        ON purchase_orders(warehouse_id);
CREATE INDEX IF NOT EXISTS ix_poi_po              ON purchase_order_items(purchase_order_id);
CREATE INDEX IF NOT EXISTS ix_poi_product         ON purchase_order_items(product_id);
CREATE INDEX IF NOT EXISTS ix_tickets_customer    ON support_tickets(customer_id);
CREATE INDEX IF NOT EXISTS ix_tickets_order       ON support_tickets(order_id);
CREATE INDEX IF NOT EXISTS ix_tickets_assignee    ON support_tickets(assigned_to);

-- ===== Cross-row rules (a foreign key alone can't express these) =====
-- An order may only ship to an address of the same customer.
CREATE TRIGGER IF NOT EXISTS tr_order_address_ins BEFORE INSERT ON orders
WHEN NEW.shipping_address_id IS NOT NULL AND
     (SELECT customer_id FROM addresses WHERE id = NEW.shipping_address_id) IS NOT NEW.customer_id
BEGIN SELECT RAISE(ABORT, 'shipping address belongs to another customer'); END;
CREATE TRIGGER IF NOT EXISTS tr_order_address_upd BEFORE UPDATE OF shipping_address_id, customer_id ON orders
WHEN NEW.shipping_address_id IS NOT NULL AND
     (SELECT customer_id FROM addresses WHERE id = NEW.shipping_address_id) IS NOT NEW.customer_id
BEGIN SELECT RAISE(ABORT, 'shipping address belongs to another customer'); END;

-- A ticket's order must belong to the ticket's customer.
CREATE TRIGGER IF NOT EXISTS tr_ticket_order_ins BEFORE INSERT ON support_tickets
WHEN NEW.order_id IS NOT NULL AND
     (SELECT customer_id FROM orders WHERE id = NEW.order_id) IS NOT NEW.customer_id
BEGIN SELECT RAISE(ABORT, 'order belongs to another customer'); END;

-- A purchase order may only contain the supplier's own products.
CREATE TRIGGER IF NOT EXISTS tr_poi_supplier_ins BEFORE INSERT ON purchase_order_items
WHEN (SELECT supplier_id FROM products WHERE id = NEW.product_id) IS NOT
     (SELECT supplier_id FROM purchase_orders WHERE id = NEW.purchase_order_id)
BEGIN SELECT RAISE(ABORT, 'product is not supplied by this supplier'); END;

-- Total refunds can never exceed the payment.
CREATE TRIGGER IF NOT EXISTS tr_refund_limit_ins BEFORE INSERT ON refunds
WHEN NEW.amount + COALESCE((SELECT SUM(amount) FROM refunds
                            WHERE payment_id = NEW.payment_id AND status <> 'rejected'), 0)
     > (SELECT amount FROM payments WHERE id = NEW.payment_id)
BEGIN SELECT RAISE(ABORT, 'refunds exceed payment amount'); END;

-- A return can't exceed the quantity bought.
CREATE TRIGGER IF NOT EXISTS tr_return_qty_ins BEFORE INSERT ON returns
WHEN NEW.qty + COALESCE((SELECT SUM(qty) FROM returns
                         WHERE order_item_id = NEW.order_item_id AND status <> 'rejected'), 0)
     > (SELECT qty FROM order_items WHERE id = NEW.order_item_id)
BEGIN SELECT RAISE(ABORT, 'return quantity exceeds quantity ordered'); END;

-- Payment status may only move forward.
CREATE TRIGGER IF NOT EXISTS tr_payment_status_upd BEFORE UPDATE OF status ON payments
WHEN NEW.status <> OLD.status AND NOT (
     (OLD.status = 'pending'    AND NEW.status IN ('authorized','captured','failed')) OR
     (OLD.status = 'authorized' AND NEW.status IN ('captured','failed')) OR
     (OLD.status = 'captured'   AND NEW.status IN ('refunded','partially_refunded')) OR
     (OLD.status = 'partially_refunded' AND NEW.status = 'refunded'))
BEGIN SELECT RAISE(ABORT, 'invalid payment status change'); END;

-- ===== Customer self sign-up (NOT one of the 20 business tables; never exposed by /api/...) =====
-- One row per sign-up attempt. The one-time code is stored only as an HMAC (code_hash).
-- code_hash is NULL when the email already had an account (we send a notice, not a code).
CREATE TABLE IF NOT EXISTS signups (
  id            TEXT PRIMARY KEY,
  actor         TEXT NOT NULL,                       -- agent that started it
  email         TEXT NOT NULL,                       -- lower-cased
  name          TEXT NOT NULL,
  phone         TEXT,
  terms_version TEXT NOT NULL,                       -- what the person accepted
  consent_at    TEXT NOT NULL,
  code_hash     TEXT,
  status        TEXT NOT NULL CHECK (status IN ('pending','verified','locked','superseded','notice')),
  attempts      INTEGER NOT NULL DEFAULT 0,
  expires_at    REAL NOT NULL,
  created_at    REAL NOT NULL,
  customer_id   INTEGER REFERENCES customers(id)
);
CREATE INDEX IF NOT EXISTS ix_signups_email ON signups(email, created_at);
CREATE INDEX IF NOT EXISTS ix_signups_actor ON signups(actor, created_at);
