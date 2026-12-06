// Mappa della pagina zona: tutte le tracce delle escursioni della zona, con link alla scheda.
// I punti arrivano già semplificati dal server (TrackSimplifier) nello <script id="zone-map-data">.
(function () {
    'use strict';

    function esc(s) {
        var d = document.createElement('div');
        d.appendChild(document.createTextNode(s == null ? '' : String(s)));
        return d.innerHTML;
    }

    function init() {
        var box = document.getElementById('zone-map');
        var data = document.getElementById('zone-map-data');
        if (!box || !data || typeof L === 'undefined') return;

        var hikes;
        try { hikes = JSON.parse(data.textContent); } catch (e) { return; }
        if (!hikes.length) { box.parentNode.hidden = true; return; }

        var map = L.map(box, { scrollWheelZoom: false });
        L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
            maxZoom: 18,
            attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        }).addTo(map);

        var color = getComputedStyle(document.body).getPropertyValue('--accent').trim() || '#b8650f';
        var bounds = L.latLngBounds([]);

        hikes.forEach(function (h) {
            var info = [];
            if (h.k != null) info.push(String(h.k).replace('.', ',') + ' km');
            if (h.d != null) info.push('+' + h.d + ' m');
            var popup = '<a href="' + esc(h.u) + '"><strong>' + esc(h.t) + '</strong></a>' +
                (info.length ? '<br>' + esc(info.join(' · ')) : '');

            // Linea larga e trasparente sotto: rende la traccia facile da toccare sul telefono
            var hit = L.polyline(h.p, { color: color, weight: 18, opacity: 0 }).addTo(map);
            var line = L.polyline(h.p, { color: color, weight: 3, opacity: 0.85 }).addTo(map);
            [hit, line].forEach(function (l) {
                l.bindPopup(popup);
                l.on('mouseover', function () { line.setStyle({ weight: 6, opacity: 1 }); });
                l.on('mouseout', function () { line.setStyle({ weight: 3, opacity: 0.85 }); });
            });
            line.bindTooltip(esc(h.t), { sticky: true });
            bounds.extend(line.getBounds());
        });

        map.fitBounds(bounds, { padding: [16, 16] });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
