using System.Collections.Concurrent;
using System.Globalization;
using System.Xml.Linq;

namespace Escursioni.Web.Services;

/// <summary>
/// Traccia leggera di un'escursione per le mappe di zona: i punti del GPX semplificati
/// (Douglas-Peucker, circa 30 m) e arrotondati a 4 decimali (circa 10 m), così una zona con
/// cinquanta tracce resta qualche decina di kB nella pagina. Il risultato resta in memoria
/// finché il file GPX non cambia.
/// </summary>
public static class TrackSimplifier
{
    private const double Tolerance = 0.0003;
    private const int MaxPoints = 120;

    private static readonly ConcurrentDictionary<string, (DateTime Stamp, double[][] Points)> Cache = new();

    /// <summary>Punti [lat, lon] della traccia, o un array vuoto se il GPX manca o non si legge.</summary>
    public static double[][] Load(string webRoot, long wikilocId)
    {
        var path = Path.Combine(webRoot, "media", "gpx", wikilocId + ".gpx");
        if (!File.Exists(path))
            return [];
        var stamp = File.GetLastWriteTimeUtc(path);
        if (Cache.TryGetValue(path, out var hit) && hit.Stamp == stamp)
            return hit.Points;

        double[][] points;
        try
        {
            points = Simplify(Read(path));
        }
        catch (System.Xml.XmlException)
        {
            points = [];
        }
        Cache[path] = (stamp, points);
        return points;
    }

    private static List<(double Lat, double Lon)> Read(string path)
    {
        var doc = XDocument.Load(path);
        var list = new List<(double, double)>();
        foreach (var e in doc.Descendants().Where(e => e.Name.LocalName is "trkpt" or "rtept"))
        {
            if (double.TryParse((string?)e.Attribute("lat"), NumberStyles.Float, CultureInfo.InvariantCulture, out var lat)
                && double.TryParse((string?)e.Attribute("lon"), NumberStyles.Float, CultureInfo.InvariantCulture, out var lon))
                list.Add((lat, lon));
        }
        return list;
    }

    private static double[][] Simplify(List<(double Lat, double Lon)> pts)
    {
        if (pts.Count < 2)
            return [];
        var tolerance = Tolerance;
        List<int> keep;
        // Se resta troppo dettagliata si allarga la tolleranza
        do
        {
            keep = DouglasPeucker(pts, tolerance);
            tolerance *= 1.5;
        } while (keep.Count > MaxPoints);
        return keep.Select(i => new[] { Math.Round(pts[i].Lat, 4), Math.Round(pts[i].Lon, 4) }).ToArray();
    }

    private static List<int> DouglasPeucker(List<(double Lat, double Lon)> pts, double tolerance)
    {
        var keep = new bool[pts.Count];
        keep[0] = keep[^1] = true;
        var stack = new Stack<(int, int)>();
        stack.Push((0, pts.Count - 1));
        while (stack.Count > 0)
        {
            var (a, b) = stack.Pop();
            double maxDist = 0;
            var index = -1;
            for (var i = a + 1; i < b; i++)
            {
                var d = Distance(pts[i], pts[a], pts[b]);
                if (d > maxDist) { maxDist = d; index = i; }
            }
            if (index >= 0 && maxDist > tolerance)
            {
                keep[index] = true;
                stack.Push((a, index));
                stack.Push((index, b));
            }
        }
        return Enumerable.Range(0, pts.Count).Where(i => keep[i]).ToList();
    }

    /// <summary>Distanza (in gradi) del punto p dal segmento a-b.</summary>
    private static double Distance((double Lat, double Lon) p, (double Lat, double Lon) a, (double Lat, double Lon) b)
    {
        double dx = b.Lon - a.Lon, dy = b.Lat - a.Lat;
        var len = dx * dx + dy * dy;
        var t = len == 0 ? 0 : Math.Clamp(((p.Lon - a.Lon) * dx + (p.Lat - a.Lat) * dy) / len, 0, 1);
        double x = a.Lon + t * dx - p.Lon, y = a.Lat + t * dy - p.Lat;
        return Math.Sqrt(x * x + y * y);
    }
}
