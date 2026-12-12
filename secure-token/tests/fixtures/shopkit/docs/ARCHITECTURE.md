# Architecture

- `shop/money.py` is the only place amounts are created; everything else passes `Money`.
- Pricing (`pricing.py`) and tax (`tax.py`) never round totals: they round per line.
- `inventory.py` keeps on-hand and reserved stock; availability is on-hand minus reserved.
- `orders.py` is a strict state machine: TRANSITIONS lists every allowed move.
- `storage.py` applies MIGRATIONS in order and records them in schema_migrations.
- Security: `auth.py` compares MACs in constant time; `files.py` confines uploads to one root;
  `storage.py` binds every SQL parameter; `textutil.render_product_card` escapes all user values.
