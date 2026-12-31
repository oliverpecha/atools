// swift-tools-version: 6.0

import PackageDescription

let package = Package(
    name: "AtoolsMobile",
    platforms: [
        .iOS(.v17),
    ],
    products: [
        .library(
            name: "AtoolsMobile",
            targets: ["AtoolsMobile"]
        ),
    ],
    targets: [
        .target(
            name: "AtoolsMobile"
        ),
    ]
)
