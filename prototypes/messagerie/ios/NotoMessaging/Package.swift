// swift-tools-version: 5.10
// Prototype only. Not referenced by project.yml, so the nōto app build is
// unchanged. To try it: add this package to a scratch app target, or open it
// in Xcode and run against ../../server/dev/run.sh (iOS simulator reaches
// 127.0.0.1 on the Mac).
import PackageDescription

let package = Package(
    name: "NotoMessaging",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "NotoMessaging", targets: ["NotoMessaging"])],
    dependencies: [
        // Same Rust core as Element X iOS (matrix-rust-sdk via UniFFI).
        // Date-tagged releases; pin exactly, the FFI API moves between tags.
        .package(url: "https://github.com/matrix-org/matrix-rust-components-swift", exact: "26.11.23"),
    ],
    targets: [
        .target(
            name: "NotoMessaging",
            dependencies: [.product(name: "MatrixRustSDK", package: "matrix-rust-components-swift")],
            swiftSettings: [.swiftLanguageMode(.v6)]
        ),
    ]
)
