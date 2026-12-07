"""Smoke-check the existing loopback MongoDB using a fresh, disposable namespace."""
from uuid import uuid4

from pymongo import MongoClient


def require(condition, step):
    if not condition:
        raise RuntimeError(f"FAIL {step}")
    print(f"PASS {step}", flush=True)


def main():
    name = f"lab_env_{uuid4().hex}"
    with MongoClient(
        "mongodb://127.0.0.1:27017/?directConnection=true",
        serverSelectionTimeoutMS=2500,
        socketTimeoutMS=5000,
    ) as client:
        require(client.admin.command("ping").get("ok") == 1, "loopback-ping")
        hello = client.admin.command("hello")
        print("Topology:", "replica set" if hello.get("setName") else "mongos" if hello.get("msg") == "isdbgrid" else "standalone")
        print("MongoDB server:", client.server_info()["version"])
        db = client[name]
        require(not db.list_collection_names(), "fresh-namespace")
        print("Temporary database:", name, flush=True)
        # Only clean up after this run has successfully created its own collection.
        records = db.create_collection("probe", check_exists=False)
        try:
            result = records.insert_one({"_id": "probe", "state": "initial"})
            require(result.acknowledged and result.inserted_id == "probe", "insert")
            require(records.find_one({"state": "initial"}) == {"_id": "probe", "state": "initial"}, "filtered-query")
            result = records.update_one({"_id": "probe"}, {"$set": {"state": "updated"}})
            require(result.modified_count == 1 and records.count_documents({"state": "updated"}) == 1, "update-and-readback")
            result = records.delete_one({"_id": "probe"})
            require(result.deleted_count == 1 and records.find_one({"_id": "probe"}) is None, "delete-and-verify")
        finally:
            client.drop_database(name)
            require(not db.list_collection_names(), "cleanup-no-collections")


if __name__ == "__main__":
    main()
