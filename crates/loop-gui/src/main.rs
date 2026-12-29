use loop_core::LoopPaths;

#[tokio::main]
async fn main() -> eframe::Result<()> {
    let paths = LoopPaths::discover();
    let db_path = paths.database();
    let app = loop_gui::load(db_path).await;
    loop_gui::run(app)
}
