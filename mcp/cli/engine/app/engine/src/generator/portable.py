"""Per-worker FreeType backend, API compatible with F6.6 text_layout (inches)."""
from functools import lru_cache
import math,sys
import fontset

DPI=720
calls={'measure':0,'glyph_check':0,'sessions':0}
class PortableFont:
    def __init__(self,family):
        chosen=fontset.info()
        self.family=chosen['family']
        self.requested=family
        self.aliases=tuple(sorted(set(chosen['regular']['aliases'])|{self.family}))
        if family not in self.aliases:raise fontset.FontError('FONT_MISSING','Family differs from selected identity')
        self.measure=lru_cache(8192)(self._measure)
        self.check_glyphs=lru_cache(2048)(self._check)
    def __enter__(self):
        calls['sessions']+=1
        return self
    def __exit__(self,*_):
        self.measure.cache_clear();self.check_glyphs.cache_clear()
    def _check(self,text,points,bold):
        calls['glyph_check']+=1
        return fontset.missing(text,bold)
    def _measure(self,text,points,bold):
        if 'visio_core.execution' in sys.modules:sys.modules['visio_core.execution'].poll()
        calls['measure']+=1
        if not math.isfinite(points) or points<=0:raise ValueError('invalid font size')
        missing=self.check_glyphs(text,points,bold)
        if missing:raise fontset.FontError('FONT_GLYPH_MISSING',f'U+{ord(missing):04X}',character=missing)
        f=fontset.font(max(1,round(points*DPI/72)),bold)
        # Advance preserves leading and trailing whitespace. Ink is tracked separately.
        # Preserve the Core writer's 1.30 em text envelope (including leading).
        # This accommodates the renderer's 1.18 em pitch. Expand for taller
        # actual ink, not for unrelated extrema in a font's global metrics.
        height=points*DPI/72*1.30
        for line in text.split('\n'):
            _,top,_,bottom=f.getbbox(line)
            height=max(height,bottom-top)
        width=max(f.getlength(line) for line in text.split('\n'))
        return width/DPI*1.05,height/DPI*1.04

def choose(q):
    c=q['content']
    strings=[c.get('title') or '', '中']
    for key,field in [('nodes','text'),('lanes','title'),('groups','title'),('edges','label')]:
        strings.extend(v.get(field) or '' for v in c.get(key,[]))
    families=[d.get('fontFamily') for d in (q.get('resources') or {},q.get('layout_intent') or {}) if 'fontFamily' in d]
    if len(set(families))>1:raise fontset.FontError('INVALID_FONT','Conflicting explicit family names')
    return fontset.select('\n'.join(strings),explicit=families[0] if families else None)

def vertical_pitch(text,points,bold,requested_pt=0):
    """Minimum safe center advance, in 216 dpi pixels, for centered upright ink.
    Each origin may independently round by half a pixel. Check both paint scales.
    """
    nominal=(points+requested_pt)*216/72
    required=points*216/72
    for factor in (1,2):
        face=fontset.font(round(points*216/72*factor),bool(bold))
        for line in text.split('\n'):
            previous=None
            for ch in line:
                mask=face.getmask(ch,'L').getbbox()
                if not mask:
                    previous=None
                    continue
                l,t,r,b=face.getbbox(ch)
                center=(b-t)*.5
                if previous is not None:
                    required=max(required,(previous+center-mask[1]+1)/factor)
                previous=mask[3]-center
    return max(nominal,required)

def check_vertical(geometry):
    result={}
    for name,style in geometry['node_style'].items():
        if not style.get('_verticalText'):continue
        pt=style['fontSize']
        declared=(pt+(style.get('_letterSpacePt') or 0))*3
        needed=vertical_pitch(style['text'],pt,style.get('bold'))
        if declared<needed:raise ValueError(('insufficient vertical ink clearance',name,declared,needed))
        result[name]=dict(declared_px=declared,required_px=needed)
    return result
