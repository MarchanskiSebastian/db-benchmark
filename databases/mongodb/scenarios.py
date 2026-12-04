"""The 24 CRUD scenarios of docs/scenarios.md for MongoDB (pymongo).

Every scenario is Scenario(name, run, setup, cleanup, params); run(db, params) is the timed
part, with the same IDs and parameters as the other engines. `db` is the store Database;
scenarios that the contract runs "in one transaction" across several documents use a session
transaction on db.client (the container is a single-node replica set). Single-document writes
are atomic on their own. Smoke test (from repo root, data loaded):
    python databases/mongodb/scenarios.py [--only C1,R4]
"""

import argparse
import sys
import time
from collections import namedtuple
from datetime import datetime

from pymongo import UpdateOne

from load import COLLECTIONS, connect

TEMP = 900_000_000
NOW = datetime(2026, 6, 30, 12, 0, 0)

Scenario = namedtuple("Scenario", "name run setup cleanup params", defaults=(None, None, {}))


def transaction(db, work):
    """Run work(session) in one multi-document transaction, retried on transient errors."""
    with db.client.start_session() as session:
        return session.with_transaction(work)


def purge_temp(db, params=None):
    """Remove every document in the reserved id range; children are embedded, so they go too."""
    for name in COLLECTIONS:
        db[name].delete_many({"_id": {"$gte": TEMP}})


def customer_docs(first_id, count, last_name="User", created_at=NOW, tag="c", addresses=0, address_id=TEMP):
    return [{
        "_id": first_id + n, "first_name": "Bench", "last_name": last_name,
        "email": f"bench.{tag}.{n}@example.com", "phone": "+1-555-000-0000", "created_at": created_at,
        "addresses": [
            {"address_id": address_id + a, "street": f"{a + 1} Benchmark Street", "city": "Springfield",
             "postal_code": "12345", "country": "US", "is_default": a == 0}
            for a in range(addresses)
        ],
    } for n in range(count)]


def order_docs(db, first_id, count, customer_id, address_id, product_ids, created_at, shipped_at=None, session=None):
    """Orders with one embedded item per product (quantity 1, current price), payment and shipment."""
    prices = {p["_id"]: p["price"] for p in db.products.find({"_id": {"$in": product_ids}}, {"price": 1},
                                                             session=session)}
    total = round(sum(prices[p] for p in product_ids), 2)
    docs = []
    for o in range(first_id, first_id + count):
        items = [{"item_id": TEMP + (o - TEMP) * len(product_ids) + n, "product_id": p,
                  "quantity": 1, "unit_price": prices[p]}
                 for n, p in enumerate(product_ids)]
        docs.append({
            "_id": o, "customer_id": customer_id, "address_id": address_id,
            "status": "shipped" if shipped_at else "paid", "total_amount": total, "created_at": created_at,
            "items": items,
            "payment": {"payment_id": o, "method": "credit_card", "status": "completed", "amount": total,
                        "paid_at": created_at},
            "shipment": {"shipment_id": o, "carrier": "UPS", "tracking_number": f"BENCH{o}",
                         "shipped_at": shipped_at, "delivered_at": None} if shipped_at else None,
        })
    return docs


def product_doc(db, product_id, category, brand, specs, stock=(), session=None):
    """A product with category and brand embedded from the reference collections."""
    c = db.categories.find_one({"name": category}, session=session)
    b = db.brands.find_one({"name": brand}, session=session)
    return {
        "_id": product_id, "sku": f"BENCH-{product_id}", "name": f"{brand} Benchmark {category}",
        "category": {"id": c["_id"], "name": c["name"]}, "brand": {"id": b["_id"], "name": b["name"]},
        "price": 699.99, "release_date": datetime(2026, 6, 1), "specs": dict(specs),
        "stock": [{"supplier_id": s, "warehouse": "Reno NV", "quantity": 10, "updated_at": NOW} for s in stock],
    }


GPU_SPECS = {"chipset": "GeForce RTX 5070 Ti", "gpu_vendor": "NVIDIA", "vram_gb": 16,
             "memory_type": "GDDR7", "tdp_w": 300, "length_mm": 305}


# Create

def c1(db, p):
    db.customers.insert_one(customer_docs(p["id"], 1, tag="c1")[0])
    return 1


def c2(db, p):
    # One insertMany: the driver sends the 1000 documents as a single batch.
    return len(db.customers.insert_many(customer_docs(p["first_id"], p["count"], tag="c2")).inserted_ids)


def c3(db, p):
    # Items and payment are embedded, so the whole order is one atomic single-document insert.
    doc = order_docs(db, p["order_id"], 1, p["customer_id"], p["address_id"], p["product_ids"], p["created_at"])[0]
    db.orders.insert_one(doc)
    return len(doc["items"])


def c4(db, p):
    db.products.insert_one(product_doc(db, p["id"], p["category"], p["brand"], p["specs"]))
    return len(p["specs"])


def c5(db, p):
    def work(session):
        docs = order_docs(db, p["first_id"], p["count"], p["customer_id"], p["address_id"], p["product_ids"],
                          p["created_at"], session=session)
        db.orders.insert_many(docs, session=session)
        return sum(len(d["items"]) for d in docs)
    return transaction(db, work)


def c6(db, p):
    db.customers.insert_one(customer_docs(p["customer_id"], 1, tag="c6", addresses=2, address_id=p["address_id"])[0])
    return 2


# Read

def r1(db, p):
    return list(db.products.find({"_id": p["product_id"]},
                                 {"sku": 1, "name": 1, "price": 1, "category.name": 1, "brand.name": 1}))


def r2(db, p):
    return list(db.customers.find({"last_name": p["last_name"]}, {"first_name": 1, "last_name": 1, "email": 1}))


def r3(db, p):
    return list(db.products.find({"category.name": p["category"], "price": {"$gte": p["min_price"],
                                                                           "$lte": p["max_price"]}},
                                 {"name": 1, "price": 1})
                .sort([("price", 1), ("_id", 1)]).limit(p["limit"]))


def product_lookup(local_field):
    """Order items reference products by id, so names come from a $lookup like the SQL join."""
    return {"$lookup": {"from": "products", "localField": local_field, "foreignField": "_id", "as": "product",
                        "pipeline": [{"$project": {"name": 1}}]}}


def r4(db, p):
    return list(db.orders.aggregate([
        {"$match": {"created_at": {"$gte": p["from"], "$lt": p["to"]}, "status": {"$ne": "cancelled"}}},
        {"$unwind": "$items"},
        {"$group": {"_id": "$items.product_id", "sold": {"$sum": "$items.quantity"}}},
        {"$sort": {"sold": -1, "_id": 1}},
        {"$limit": p["limit"]},
        product_lookup("_id"),
        {"$project": {"name": {"$first": "$product.name"}, "sold": 1}},
    ]))


def r5(db, p):
    # One row per item, like SQL.
    return list(db.orders.aggregate([
        {"$match": {"customer_id": p["customer_id"]}},
        {"$sort": {"created_at": -1, "_id": 1}},
        {"$unwind": "$items"},
        product_lookup("items.product_id"),
        {"$project": {"created_at": 1, "status": 1, "total_amount": 1, "product_id": "$items.product_id",
                      "name": {"$first": "$product.name"}, "quantity": "$items.quantity",
                      "unit_price": "$items.unit_price"}},
    ]))


def r6(db, p):
    # One round trip: the CPU's socket feeds a self-$lookup on products.
    return list(db.products.aggregate([
        {"$match": {"_id": p["cpu_id"]}},
        {"$lookup": {
            "from": "products", "let": {"socket": "$specs.socket"}, "as": "boards",
            "pipeline": [
                {"$match": {"category.name": "Motherboard", "$expr": {"$eq": ["$specs.socket", "$$socket"]}}},
                {"$project": {"name": 1, "price": 1}},
            ],
        }},
        {"$unwind": "$boards"},
        {"$replaceWith": "$boards"},
        {"$sort": {"price": 1, "_id": 1}},
    ]))


# Update

def u1_setup(db, p):
    return {**p, "old": db.products.find_one({"_id": p["product_id"]}, {"price": 1})["price"]}


def u1(db, p):
    return db.products.update_one({"_id": p["product_id"]}, {"$set": {"price": p["price"]}}).modified_count


def u1_cleanup(db, p):
    db.products.update_one({"_id": p["product_id"]}, {"$set": {"price": p["old"]}})


def brand_category(p):
    return {"brand.name": p["brand"], "category.name": p["category"]}


def u2_setup(db, p):
    return {**p, "old": list(db.products.find(brand_category(p), {"price": 1}))}


def u2(db, p):
    return db.products.update_many(
        brand_category(p), [{"$set": {"price": {"$round": [{"$multiply": ["$price", p["factor"]]}, 2]}}}],
    ).modified_count


def u2_cleanup(db, p):
    if p["old"]:
        db.products.bulk_write([UpdateOne({"_id": d["_id"]}, {"$set": {"price": d["price"]}}) for d in p["old"]])


def u3_setup(db, p):
    old = db.products.find_one({"_id": p["product_id"]}, {"specs": 1})["specs"][p["name"]]
    return {**p, "old": old}


def u3(db, p):
    return db.products.update_one({"_id": p["product_id"]},
                                  {"$set": {f"specs.{p['name']}": p["value"]}}).modified_count


def u3_cleanup(db, p):
    db.products.update_one({"_id": p["product_id"]}, {"$set": {f"specs.{p['name']}": p["old"]}})


def u4_setup(db, p):
    ids = [i["product_id"] for i in db.orders.find_one({"_id": p["order_id"]}, {"items": 1})["items"]]
    return {**p, "old": list(db.products.find({"_id": {"$in": ids}}, {"stock": 1}))}


def decrement_lowest_supplier(quantity):
    """Pipeline update: lower the quantity of the stock entry with the lowest supplier_id, floored at 0."""
    return [{"$set": {"stock": {"$let": {
        "vars": {"first": {"$min": "$stock.supplier_id"}},
        "in": {"$map": {"input": "$stock", "as": "s", "in": {"$cond": [
            {"$eq": ["$$s.supplier_id", "$$first"]},
            {"$mergeObjects": ["$$s", {"quantity": {"$max": [{"$subtract": ["$$s.quantity", quantity]}, 0]}}]},
            "$$s",
        ]}}},
    }}}}]


def u4(db, p):
    def work(session):
        order = db.orders.find_one({"_id": p["order_id"]}, {"items.product_id": 1, "items.quantity": 1},
                                   session=session)
        ops = [UpdateOne({"_id": i["product_id"]}, decrement_lowest_supplier(i["quantity"])) for i in order["items"]]
        return db.products.bulk_write(ops, session=session).matched_count
    return transaction(db, work)


def u4_cleanup(db, p):
    db.products.bulk_write([UpdateOne({"_id": d["_id"]}, {"$set": {"stock": d["stock"]}}) for d in p["old"]])


def u5_setup(db, p):
    order = db.orders.find_one({"status": "paid"}, {"shipment": 1}, sort=[("_id", 1)])
    return {**p, "order_id": order["_id"], "old": order["shipment"]}


def u5(db, p):
    # The shipment is embedded, so status and shipment change in one atomic document update.
    return db.orders.update_one({"_id": p["order_id"]}, {"$set": {
        "status": "shipped",
        "shipment": {"shipment_id": TEMP, "carrier": p["carrier"], "tracking_number": f"BENCH{p['order_id']}",
                     "shipped_at": p["shipped_at"], "delivered_at": None},
    }}).modified_count


def u5_cleanup(db, p):
    db.orders.update_one({"_id": p["order_id"]}, {"$set": {"status": "paid", "shipment": p["old"]}})


def u6_filter(p):
    return {"status": "pending", "created_at": {"$lt": p["before"]}}


def u6_setup(db, p):
    return {**p, "old": [d["_id"] for d in db.orders.find(u6_filter(p), {"_id": 1})]}


def u6(db, p):
    # Payment is embedded, so one update changes both statuses; the transaction makes the
    # multi-document update all-or-nothing like the single SQL statement.
    def work(session):
        return db.orders.update_many(u6_filter(p), {"$set": {"status": "cancelled", "payment.status": "refunded"}},
                                     session=session).modified_count
    return transaction(db, work)


def u6_cleanup(db, p):
    db.orders.update_many({"_id": {"$in": p["old"]}}, {"$set": {"status": "pending", "payment.status": "pending"}})


# Delete: setup creates the victims in the reserved id range, cleanup purges leftovers.

def d1_setup(db, p):
    db.customers.insert_one(customer_docs(p["customer_id"], 1, tag="d1")[0])
    return p


def d1(db, p):
    return db.customers.delete_one({"_id": p["customer_id"]}).deleted_count


def d2_setup(db, p):
    db.customers.insert_many(customer_docs(TEMP, p["count"], last_name=p["last_name"],
                                           created_at=datetime(2019, 6, 1), tag="d2"))
    return p


def d2(db, p):
    return db.customers.delete_many({"last_name": p["last_name"], "created_at": {"$lt": p["before"]}}).deleted_count


def d3_setup(db, p):
    db.customers.insert_one(customer_docs(p["customer_id"], 1, tag="d3", addresses=2)[0])
    db.orders.insert_many(order_docs(db, TEMP, 5, p["customer_id"], TEMP, [1, 2, 3], NOW,
                                     shipped_at=datetime(2026, 6, 30, 18, 0, 0)))
    return p


def d3(db, p):
    # No cascade across collections: orders (with embedded items, payment, shipment) and the
    # customer (with embedded addresses) are deleted explicitly in one transaction.
    def work(session):
        orders = db.orders.delete_many({"customer_id": p["customer_id"]}, session=session).deleted_count
        return orders + db.customers.delete_one({"_id": p["customer_id"]}, session=session).deleted_count
    return transaction(db, work)


def d4_setup(db, p):
    db.products.insert_one(product_doc(db, p["product_id"], "GPU", "MSI", GPU_SPECS, stock=(1, 2)))
    return p


def d4(db, p):
    # Specs, stock and the category / brand references are all inside the product document.
    return db.products.delete_one({"_id": p["product_id"]}).deleted_count


def d5_setup(db, p):
    db.orders.insert_many(order_docs(db, TEMP, p["count"], 1, 1, [1, 2], datetime(2019, 6, 1)))
    return p


def d5(db, p):
    return db.orders.delete_many({"created_at": {"$lt": p["before"]}}).deleted_count


def d6_setup(db, p):
    db.orders.insert_one(order_docs(db, p["order_id"], 1, 1, 1, [1, 2, 3], NOW,
                                    shipped_at=datetime(2026, 6, 30, 18, 0, 0))[0])
    return p


def d6(db, p):
    return db.orders.delete_one({"_id": p["order_id"]}).deleted_count


SCENARIOS = {
    "C1": Scenario("Single insert", c1, None, purge_temp, {"id": TEMP}),
    "C2": Scenario("Batch insert 1000", c2, None, purge_temp, {"first_id": TEMP, "count": 1000}),
    "C3": Scenario("Insert order with items", c3, None, purge_temp,
                   {"order_id": TEMP, "customer_id": 1, "address_id": 1, "product_ids": [1, 2, 3], "created_at": NOW}),
    "C4": Scenario("Insert product with specs", c4, None, purge_temp,
                   {"id": TEMP, "category": "GPU", "brand": "MSI", "specs": GPU_SPECS}),
    "C5": Scenario("Batch insert orders", c5, None, purge_temp,
                   {"first_id": TEMP, "count": 1000, "customer_id": 1, "address_id": 1, "product_ids": [1, 2],
                    "created_at": NOW}),
    "C6": Scenario("Insert customer with addresses", c6, None, purge_temp,
                   {"customer_id": TEMP, "address_id": TEMP}),
    "R1": Scenario("Read by primary key", r1, params={"product_id": 42}),
    "R2": Scenario("Read by non-indexed field", r2, params={"last_name": "Smith"}),
    "R3": Scenario("Range query + sort + limit", r3,
                   params={"category": "GPU", "min_price": 300, "max_price": 800, "limit": 20}),
    "R4": Scenario("Aggregation", r4,
                   params={"from": datetime(2026, 5, 31), "to": datetime(2026, 6, 30), "limit": 10}),
    "R5": Scenario("Join / lookup", r5, params={"customer_id": 1}),
    "R6": Scenario("Compatible parts lookup", r6, params={"cpu_id": 1}),
    "U1": Scenario("Update one record", u1, u1_setup, u1_cleanup, {"product_id": 42, "price": 199.99}),
    "U2": Scenario("Bulk update by condition", u2, u2_setup, u2_cleanup,
                   {"brand": "MSI", "category": "GPU", "factor": 1.10}),
    "U3": Scenario("Update nested / attribute field", u3, u3_setup, u3_cleanup,
                   {"product_id": 1, "name": "boost_clock_ghz", "value": 6.2}),
    "U4": Scenario("Update stock after order", u4, u4_setup, u4_cleanup, {"order_id": 1}),
    "U5": Scenario("Ship an order", u5, u5_setup, u5_cleanup, {"carrier": "UPS", "shipped_at": NOW}),
    "U6": Scenario("Bulk status change", u6, u6_setup, u6_cleanup, {"before": datetime(2025, 1, 1)}),
    "D1": Scenario("Delete one", d1, d1_setup, purge_temp, {"customer_id": TEMP}),
    "D2": Scenario("Delete by condition", d2, d2_setup, purge_temp,
                   {"count": 1000, "last_name": "Tempbench", "before": datetime(2020, 1, 1)}),
    "D3": Scenario("Cascading delete", d3, d3_setup, purge_temp, {"customer_id": TEMP}),
    "D4": Scenario("Delete product with specs", d4, d4_setup, purge_temp, {"product_id": TEMP}),
    "D5": Scenario("Delete old records", d5, d5_setup, purge_temp, {"count": 500, "before": datetime(2020, 1, 1)}),
    "D6": Scenario("Delete one order", d6, d6_setup, purge_temp, {"order_id": TEMP}),
}


def fingerprint(db):
    """Per-collection document count and dbHash (MD5 over every document's BSON, in _id order)."""
    names = ["categories", "brands", *COLLECTIONS]
    hashes = db.command("dbHash", collections=names)["collections"]
    return {name: (db[name].count_documents({}), hashes.get(name)) for name in names}


def summary(result):
    return f"{len(result)} rows" if isinstance(result, list) else f"{result} affected"


def smoke(db, ids):
    before = fingerprint(db)
    failures = []
    for sid in ids:
        s = SCENARIOS[sid]
        params = s.setup(db, dict(s.params)) if s.setup else dict(s.params)
        start = time.perf_counter()
        try:
            result = s.run(db, params)
        except Exception as exc:
            result = exc
        elapsed = (time.perf_counter() - start) * 1000
        if s.cleanup:
            s.cleanup(db, params)
        after = fingerprint(db)
        changed = [name for name in before if after[name] != before[name]]
        ok = not isinstance(result, Exception) and not changed
        if not ok:
            failures.append(sid)
        detail = result if isinstance(result, Exception) else summary(result)
        state = f"  state changed: {', '.join(changed)}" if changed else ""
        print(f"{'OK  ' if ok else 'FAIL'} {sid} {s.name:<32} {elapsed:9.1f} ms  {detail}{state}")
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="comma-separated scenario ids (default: all)")
    args = parser.parse_args()
    ids = args.only.split(",") if args.only else list(SCENARIOS)
    db = connect()
    failures = smoke(db, ids)
    db.client.close()
    print(f"{len(ids) - len(failures)}/{len(ids)} scenarios passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
