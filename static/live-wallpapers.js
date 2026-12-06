const liveWallpaperClasses = {
    aurora: "live-aurora",
    floating_dots: "live-dots",
    flowing_waves: "live-waves",
    starfield: "live-starfield",
    floating_bubbles: "live-bubbles",
    clouds: "live-clouds",
    geometric: "live-geometric"
};

function applyLiveWallpaperStyle(element, style) {
    let isLive = false;
    for (const [name, className] of Object.entries(liveWallpaperClasses)) {
        const selected = name === style;
        element.classList.toggle(className, selected);
        isLive ||= selected;
    }
    element.classList.toggle("live-wallpaper", isLive);
    return isLive;
}
