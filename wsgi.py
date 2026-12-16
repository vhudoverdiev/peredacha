from app import create_app

app = create_app()

start_demo_pool = app.extensions.get("start_demo_workspace_pool")
if start_demo_pool is not None:
    start_demo_pool()
