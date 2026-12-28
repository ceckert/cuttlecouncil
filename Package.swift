// swift-tools-version: 5.9
import PackageDescription

// SwiftPM provides a build target for CodeQL and local compiler checks.
// macos/build.sh still assembles and signs the menu bar application bundle.
let package = Package(
    name: "CuttleCouncil",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "CuttleCouncil",
            path: "macos",
            exclude: ["build.sh"],
            sources: ["CuttleCouncil.swift", "LoginItem.swift"]
        ),
        .testTarget(name: "CuttleCouncilTests", dependencies: ["CuttleCouncil"])
    ]
)
