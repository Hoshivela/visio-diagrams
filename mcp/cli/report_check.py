"""Read-only validation of the two offline report templates shipped with I1.4."""
import json
import re
from html.parser import HTMLParser
from pathlib import PureWindowsPath
from urllib.parse import unquote
from xml.etree.ElementTree import TreeBuilder


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


class ReportParser(HTMLParser):
    # The frozen writer emits explicit end tags except for meta and img.
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tree = TreeBuilder()
        self.stack = []
        self.ids = set()
        self.refs = set()
        self.finished = False

    def handle_starttag(self, tag, attrs):
        check(not self.finished and (self.stack or tag == 'html'), '文档根结构错误')
        attr = dict(attrs)
        check(len(attr) == len(attrs), '属性重复')
        check(tag not in ('base', 'script', 'template', 'noscript') and
              not {'hidden', 'style', 'srcset'}.intersection(attr), '模板外元素或隐藏内容')
        if tag == 'meta':
            check((attr.get('http-equiv') or '').lower() != 'refresh', '页面重定向')
        if 'id' in attr:
            check(attr['id'] and attr['id'] not in self.ids, '锚点为空或重复')
            self.ids.add(attr['id'])
        node = self.tree.start(tag, attr)
        check(('href' in attr) == (tag == 'a') and ('src' in attr) == (tag == 'img'),
              '链接或图片属性位置错误')
        if tag in ('a', 'img'):
            self.refs.add(node)
        if tag in ('meta', 'img'):
            self.tree.end(tag)
        else:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        check(tag in ('meta', 'img'), '错误的自闭合标签')
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if self.stack:
            self.tree.data(data)
        else:
            check(not data.strip(), '文档外有多余内容')

    def handle_endtag(self, tag):
        check(self.stack and self.stack.pop() == tag, '标签未配对')
        self.tree.end(tag)
        self.finished = not self.stack

    def parse(self, source):
        self.feed(source)
        self.close()
        check(self.finished and not self.stack, '报告为空或截断')
        return self.tree.close()


def one(parent, path):
    nodes = parent.findall(path)
    check(len(nodes) == 1, '缺少或重复 '+path)
    return nodes[0]


def text(node):
    return ''.join(node.itertext()).strip()


def local_file(base, name):
    # name is generated from trusted template roles and an already checked job ID.
    path = base/name
    check(path.resolve() == path and path.is_file() and path.stat().st_size,
          name+' 缺失、为空或被重定向')
    return path


def summary(req):
    content = req['content']
    nodes, edges = content['nodes'], content['edges']
    kind = {'architecture':'架构图', 'flow':'流程图', 'swimlane':'泳道图', 'tree':'树形图'}[req['diagram_type']]
    title = content.get('title') or ('、'.join(n['text'] or n['id'] for n in nodes[:3])
                                     + ('等' if len(nodes) > 3 else ''))
    labels = sum(bool(e.get('label')) for e in edges)
    parts = [kind, f'{len(nodes)} 个节点', f'{len(edges)} 条边', f'{labels} 个边标签']
    if content.get('lanes'):
        parts.append('泳道 '+'、'.join(str(lane.get('title', '')) for lane in content['lanes']))
    if content.get('groups'):
        parts.append('视觉分区 '+'、'.join(group['title'] for group in content['groups']))
    return str(title).strip(), '　·　'.join(parts).strip()


# Single reports precede chain.json and result.json. Only the batch can link to them.
SHARED = {'原始请求':'request.json', '本次布局':'geometry.json', '身份映射':'map.json',
          '矢量预览':'read/preview.svg', '文件事实':'read/facts.json', '文件诊断':'read/diagnostics.json',
          '回读访问':'read/access.json', '对照明细':'comparison.json', '生成访问':'generate-access.json',
          '回读封存':'read-seal.json'}
ROOT_ONLY = {'封存链':'chain.json', '运行回执':'result.json', '单题页':'review.html'}


class Page:
    def __init__(self, base, single):
        self.base = base
        self.single = single
        self.parser = ReportParser()
        doc = self.parser.parse(local_file(base, 'review.html').read_text(encoding='utf8'))
        title = '单题文件审核' if single else '自主制图与文件审核'
        body = one(doc, 'body')
        check(body.get('id') == 'top' and text(one(body, 'header/div/h1')) == title, '页头或报告类型错误')
        self.main = one(body, 'main')
        check(len(self.main) and self.main[-1].tag == 'footer' and text(one(self.main, 'footer')),
              '报告尾部不完整')
        self.cards = self.main.findall('article')
        check(len(self.cards) == len(doc.findall('.//article')), '报告区位置异常')
        if not single:
            count = one(body, "header/div/div[@class='counts']/span/b")
            check(text(count) == f'0 / {len(self.cards)}', '汇总计数不符')

    def link(self, node, target):
        # HTMLParser already resolved character references. Do not unescape twice.
        raw = node.get('href' if node.tag == 'a' else 'src')
        check(raw and node in self.parser.refs, '链接为空或重复')
        self.parser.refs.remove(node)
        if raw.startswith('#'):
            anchor = unquote(raw[1:], errors='strict')
            check(anchor in self.parser.ids and target == '#'+anchor, '锚点缺失或错配 '+target)
            return
        check(not target.startswith('#'), '页内导航错误 '+target)
        check(not re.search(r'%(?:2f|5c)', raw, re.I), '路径含编码分隔符')
        value = unquote(raw, errors='strict')
        path = PureWindowsPath(value)
        check(not path.anchor and not re.search(r'[:?#\x00-\x1f]', value) and '..' not in path.parts,
              '非本地相对路径或越界 '+target)
        # Compare the intended role first. Never follow an arbitrary URL from the report.
        check(path == PureWindowsPath(target) and value.replace('\\', '/').split('/')[-1] not in ('', '.'),
              '链接错配 '+target)
        local_file(self.base, target)

    def navigation(self, rows):
        check(len(self.cards) == len(rows), '题数和报告区数量不符')
        check(one(self.main, 'h2').get('id') == 'section-1', '分组锚点错误')
        nav = self.main.findall('nav')
        check(len(nav) == 2 and len(nav[1]) == len(rows), '导航数量错误')
        self.link(one(nav[0], 'a'), '#section-1')
        for number, (a, row) in enumerate(zip(nav[1], rows), 1):
            check(a.tag == 'a' and text(a) == (row['case']+' · '+row['outcome']).strip(), f'第{number}题导航题名或结论错误')
            self.link(a, '#run-'+str(number))

    def card(self, number, row, req, diag):
        single = self.single
        card = self.cards[0 if single else number-1]
        prefix = '' if single else row['path']+'/'
        check(card.get('id') == ('single' if single else 'run-'+str(number)), '报告区编号错配')
        heading = one(card, "div[@class='row']")
        h3 = one(heading, 'h3')
        tag = one(h3, "span[@class='tag']")
        title, counts = summary(req)
        check(len(h3) == 1 and not (h3.text or '').strip() and not len(tag)
              and (tag.text or '') == ('' if single else row['case']),
              '题名不符')
        check((tag.tail or '').strip() == title, '业务标题或节点摘要不符')
        check(text(one(heading, 'span')) == '实验总判定 · '+row['outcome'], '判定不符')
        paragraphs = card.findall('p')
        check(paragraphs and text(paragraphs[0]) == counts, '图型、节点、边、标签或泳道摘要不符')
        small = card.findall('small')
        if single:
            check(not small, '单题标识区异常')
            check(len(paragraphs) >= 2 and text(paragraphs[1]) ==
                  '此页随本次回读生成。文件自检为 PASS。完整耗时、目视记录及实验结论见外层汇总。', '自检说明缺失或不符')
        else:
            check(len(small) == 2 and not len(small[0]) and text(small[0]) == '运行编号　'+row['run_id'],
                  '可见运行编号不符')
            self.link(one(small[1], 'a'), '#top')

        stages = ['需求 · PASS', '几何 · PASS', '结构 · PASS']
        if not single:
            stages = ['生成 · PASS', '回读 · PASS', *stages, '目视 · UNKNOWN']
        check([text(s) for s in one(card, "div[@class='stages']")] == stages, '阶段状态不符')
        times = one(card, "div[@class='timings']")
        timing = diag['timing']
        for key, label in [('parse_ms', '解析'), ('render_ms', '渲染')]:
            check([text(s) for s in times if text(s).startswith(label)] == [f'{label} {timing[key]:,.1f} ms'],
                  label+'时间与回读诊断不符')

        render = diag['render']
        caption = f"独立回读全图 · {render['width']} × {render['height']} px"
        evidence = [d for d in card.findall('div') if 'evidence' in d.get('class', '').split()]
        check(len(evidence) == 1 and len(card.findall('.//figure')) == 2, '全图或局部预览缺失或重复')
        figures = [one(evidence[0], 'figure'), one(evidence[0], "div[@class='detail']/figure")]
        for figure, name, label in zip(figures, ('read/preview.png', 'focus.png'),
                                       (caption, '关键局部 · 位置自左上角计，尺寸单位为像素')):
            shot = one(figure, 'a')
            image = one(shot, 'img')
            check(text(one(figure, 'figcaption')) == image.get('alt') == label, '预览尺寸或用途不符')
            self.link(shot, prefix+name)
            self.link(image, prefix+name)

        links = SHARED.copy()
        if not single:
            links.update(ROOT_ONLY)
        for a in one(card, "div[@class='links']"):
            target = links.pop(text(a), None)
            check(a.tag == 'a' and target, '未知或重复的资源入口')
            self.link(a, prefix+target)
        check(not links, '缺少资源入口 '+','.join(links))

    def finish(self):
        check(not self.parser.refs, '存在未归属的 href 或 src')


def verify_reports(out, rows):
    where = 'review.html'
    try:
        root = Page(out, False)
        root.navigation(rows)
        for number, row in enumerate(rows, 1):
            where = f'review.html 第{number}题'
            job = out/row['path']
            req = json.loads(local_file(job, 'request.json').read_bytes())
            diag = json.loads(local_file(job, 'read/diagnostics.json').read_bytes())
            root.card(number, row, req, diag)
            where = row['path']+'/review.html'
            page = Page(job, True)
            check(len(page.cards) == 1, '单题报告区数量异常')
            page.card(number, row, req, diag)
            page.finish()
        where = 'review.html'
        root.finish()
    except (ValueError, OSError, KeyError, TypeError, IndexError) as ex:
        reason = str(ex) if type(ex) is ValueError else type(ex).__name__
        raise ValueError(where+' '+reason) from ex
