"""F5.2 lane-aware guides and crossing evidence. Coordinates are top-left inches."""
from math import floor

from .. import routing as g4
from ..errors import GenerationError
from ..geometry import EPS, MIN_PARALLEL_GAP, bounds, crosses_box, intersects


# A perpendicular segment may cross an outline. Its bends, parallel tracks
# and text frames must clear both the outline and the title strip.
_INSET = max(.08, MIN_PARALLEL_GAP)
_PITCH = g4.PORT_SPACING


def headers(scene, pad=0.):
    result = []
    frames = [lane["header"] for lane in scene.get("swimlanes", ())]
    if frames and scene["page"].get("_title"):
        frames.append(scene["page"]["_title"])
    for frame in frames:
        l,t,r,b = bounds(frame,pad)
        result.append(dict(id=None,x=l,y=t,w=r-l,h=b-t))
    return result


def label_walls(scene):
    walls = headers(scene,_INSET)
    for lane in scene.get("swimlanes", ()):
        left,top,right,bottom = bounds(lane)
        for y in (top,bottom):
            walls.append(dict(id=None,x=left-_INSET,y=y-_INSET,w=right-left+2*_INSET,h=2*_INSET))
        for x in (left,right):
            walls.append(dict(id=None,x=x-_INSET,y=top-_INSET,w=2*_INSET,h=bottom-top+2*_INSET))
    return walls


class LaneRoutes:
    """Pre-allocate guides and capacity at each shared border in geometric order."""

    def __init__(self, scene, nodes):
        rows = scene["swimlanes"]
        orientation = rows[0]["orientation"]
        self.along = a = 0 if orientation=="horizontal" else 1
        self.across = b = 1-a
        self.policy = scene.get("cross_lane_channel_policy","auto")
        self.walls = label_walls(scene)
        self.bodies = [bounds(row["content"]) for row in rows]
        owners = {name:i for i,row in enumerate(rows) for name in row["members"]}
        self.boundaries = []
        self.connections = {}
        self.report = dict(orientation=orientation,policy=self.policy,pitch=_PITCH,
                           boundaries=self.boundaries,connections=self.connections)
        for i, (left,right) in enumerate(zip(rows,rows[1:])):
            before, after = self.bodies[i],self.bodies[i+1]
            low = max(before[a],after[a])+g4.CLEARANCE
            high = min(before[a+2],after[a+2])-g4.CLEARANCE
            self.boundaries.append(dict(index=i,lanes=[left["id"],right["id"]],
                at=(before[b+2]+after[b])/2,low=low,high=high,
                capacity=max(0,1+floor((high-low+EPS)/_PITCH)),order=[],slots=[]))

        for edge in scene["edges"]:
            source,target = (owners[edge[k]] for k in ("from","to"))
            lo,hi = sorted((source,target))
            ix = list(range(lo,hi))
            if source>target:
                ix.reverse()
            start,end = (g4.center(nodes[edge[k]]) for k in ("from","to"))
            mid = (start[a]+end[a])/2
            key = edge["id"]
            self.connections[key] = dict(from_lane=rows[source]["id"],to_lane=rows[target]["id"],
                first=lo,last=hi,boundaries=ix,guides={},midpoint=mid,
                returning=bool({"BACKTRACK","CYCLE_CLOSING"}.intersection(edge["flowRoles"])))
            for j in ix:
                self.boundaries[j]["order"].append(key)

        for border in self.boundaries:
            requests = border["order"]
            if len(requests)>border["capacity"]:
                raise GenerationError("LANE_CHANNEL_CAPACITY","泳道公共边界通道不足",
                                      lanes=border["lanes"],required=len(requests),capacity=border["capacity"])
            # Stable input order resolves equal projections. The route search
            # may slide a guide around a node or an already occupied port.
            requests.sort(key=lambda k:self.connections[k]["midpoint"])
            available = border["low"]
            for rank,key in enumerate(requests):
                latest = border["high"]-(len(requests)-rank-1)*_PITCH
                pos = max(available,min(latest,self.connections[key]["midpoint"]))
                self.connections[key]["guides"][str(border["index"])] = pos
                available = pos+_PITCH

    def limits(self, item):
        a,b = self.along,self.across
        bodies = self.bodies[item["first"]:item["last"]+1]
        return (max(r[a] for r in bodies)+g4.CLEARANCE,min(r[a+2] for r in bodies)-g4.CLEARANCE,
                bodies[0][b]+_INSET,bodies[-1][b+2]-_INSET)

    def crossings(self, item, points):
        """Return traversals in actual route order, rejecting reversals and grazes."""
        a,b = self.along,self.across
        low,high,top,bottom = self.limits(item)
        if any(not (low-EPS<=p[a]<=high+EPS and top-EPS<=p[b]<=bottom+EPS) for p in points):
            return None
        cuts = [self.boundaries[i] for i in item["boundaries"]]
        result = []
        for segment,(p,q) in enumerate(zip(points,points[1:])):
            if abs(p[a]-q[a])>EPS:
                if any(abs(p[b]-cut["at"])<_INSET-EPS for cut in cuts):
                    return None
                continue
            start,end = sorted((p[b],q[b]))
            for cut in cuts:
                if not start<cut["at"]<end:
                    continue
                pos = p[a]
                if any(abs(slot["position"]-pos)<_PITCH-EPS for slot in cut["slots"]):
                    return None
                result.append(dict(boundary=cut["index"],segment=segment,position=pos,
                                   point=[pos,cut["at"]] if not a else [cut["at"],pos]))
        return result if [r["boundary"] for r in result]==item["boundaries"] else None

    def accept(self, edge):
        key = edge["id"]
        item = self.connections[key]
        cuts = self.crossings(item,edge["routePoints"])
        if cuts is None:
            raise GenerationError("LANE_CROSSING_INVALID","连接未沿合法通道穿越泳道边界",edgeId=key)
        item["crossings"] = cuts
        item["ports"] = {end:dict(side=edge[end+"Port"],fraction=edge.get(end+"Fraction",.5))
                         for end in ("from","to")}
        for cut in cuts:
            slots = self.boundaries[cut["boundary"]]["slots"]
            slots.append(dict(connection_id=key,position=cut["position"]))
            slots.sort(key=lambda s:s["position"])


class LaneChannels(g4._SeparatedChannels):
    """Supply lane restrictions to both G4 cheap paths and its bounded grid search."""

    def __init__(self, scene, walls, edge, check, space, lanes):
        self.lanes_plan = lanes
        self.item = lanes.connections[edge["id"]]
        self.borders = [lanes.boundaries[i] for i in self.item["boundaries"]]
        self.low,self.high,self.top,self.bottom = lanes.limits(self.item)
        super().__init__(scene,walls,edge,check,space=space)
        self.guides[lanes.along].update(self.item["guides"].values())
        self.guides[lanes.across].update((self.top+.12,self.bottom-.12))
        for border in self.borders:
            self.guides[lanes.across].update((border["at"]-.22,border["at"]+.22))
        # G4 uses .blockers for label scoring after creating the solid obstacle
        # index. Only text must treat a passable line as a solid obstacle.
        self.blockers = walls+lanes.walls

    def clear(self, p, q):
        a,b = self.lanes_plan.along,self.lanes_plan.across
        for x in (p,q):
            if not (self.low-EPS<=x[a]<=self.high+EPS and self.top-EPS<=x[b]<=self.bottom+EPS):
                return False
        if abs(p[b]-q[b])<=EPS:
            if any(abs(p[b]-border["at"])<_INSET-EPS for border in self.borders):
                return False
        else:
            start,end = sorted((p[b],q[b]))
            for border in self.borders:
                if start<=border["at"]<=end:
                    if any(abs(slot["position"]-p[a])<_PITCH-EPS for slot in border["slots"]):
                        return False
        return super().clear(p,q)

    def score(self, points, source, target):
        score = super().score(points,source,target)
        if score is None:
            return None
        cuts = self.lanes_plan.crossings(self.item,points)
        if cuts is None:
            return None
        cost = score[-1]
        for cut in cuts:
            cost += .35*abs(cut["position"]-self.item["guides"][str(cut["boundary"])])
        if self.item["returning"] or (cuts and self.lanes_plan.policy=="perimeter"):
            b = self.lanes_plan.across
            cost += min((min(p[b]-self.top,self.bottom-p[b]) for p,q in zip(points,points[1:])
                         if abs(p[b]-q[b])<EPS),default=0.)
        return (*score[:-1],round(cost,8))


def verify(scene):
    """Recompute port and boundary evidence independently of routing order."""
    expected = LaneRoutes(scene,{node["id"]:node for node in scene["nodes"]})
    solids = headers(scene,_INSET)
    for edge in scene["edges"]:
        points = edge["routePoints"]
        if any(crosses_box(p,q,h) for p,q in zip(points,points[1:]) for h in solids):
            raise GenerationError("LANE_HEADER_COLLISION","连接进入泳道标题保护区",edgeId=edge["id"])
        if edge.get("label") and any(intersects(edge["label"],box) for box in expected.walls):
            raise GenerationError("LANE_LABEL_COLLISION","连接标签触碰泳道标题或边界",edgeId=edge["id"])
        expected.accept(edge)
    if expected.report != scene.get("lane_routing"):
        raise GenerationError("LANE_ROUTE_MISMATCH","泳道间的穿越记录、连接或端口不一致")
    return True
