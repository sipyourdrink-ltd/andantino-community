import SwiftUI

/// The catalog supplies appearance variants. Always use the two match colors together.
enum Theme {
    static let accent = Color("AccentColor")
    static let markerBackground = Color("MatchBackground")
    static let markerText = Color("MatchText")
    static let heading = Font.system(.title2, design: .serif, weight: .semibold)
}

/// The adjacent title or status carries the meaning for VoiceOver.
struct BrandImage: View {
    enum Artwork: String {
        case mark = "AndantinoMark"
        case owl = "Owl"
    }

    let artwork: Artwork
    let size: CGFloat

    var body: some View {
        Image(decorative: artwork.rawValue)
            .renderingMode(.original)
            .resizable()
            .scaledToFit()
            .frame(width: size, height: size)
    }
}

struct BrandHeading: View {
    let artwork: BrandImage.Artwork
    let title: Text

    var body: some View {
        VStack(spacing: 8) {
            BrandImage(artwork: artwork, size: 56)
            title
                .font(Theme.heading)
                .foregroundStyle(.primary)
                .multilineTextAlignment(.center)
                .accessibilityAddTraits(.isHeader)
        }
    }
}
