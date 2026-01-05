from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError

class MasterInvoice(models.Model):
    _name = 'master.invoice'
    _description = 'Master Commercial Invoice (Impor)'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _rec_name = 'name'
    _order = 'doc_date desc, id desc'

    # === 1. IDENTITAS DOKUMEN ===
    name = fields.Char(string='Nomor Invoice', required=True, copy=False, tracking=True)
    doc_date = fields.Date(string='Tanggal Invoice', required=True, default=fields.Date.context_today, tracking=True)
    
    doc_type_id = fields.Many2one('import.reference', string='Tipe Dokumen',
                                  domain=[('category', '=', 'doc_type')],
                                  help="Misal: Commercial Invoice, Proforma Invoice")

    # =========================================================
    #  [NEW] LOGIKA UX: 2 PILIHAN USER vs 3 LOGIKA SISTEM
    # =========================================================
    
    # 1. FIELD UI (YANG DILIHAT USER) - Cuma 2 Opsi
    invoice_mode_ui = fields.Selection([
        ('one_time', 'Langsung Lunas (Non-Partial)'),
        ('master', 'Bertahap (Partial)')
    ], string='Metode Pengiriman', compute='_compute_invoice_mode_ui', inverse='_inverse_invoice_mode_ui', store=False)

    # 2. FIELD SYSTEM (LOGIC MESIN) - 3 Opsi (One-Time, Master, Partial)
    invoice_scope = fields.Selection([
        ('one_time', 'Standard / One-Time'),
        ('master', 'Master Contract (Induk)'),
        ('partial', 'Partial Invoice (Anak)')
    ], string='Mode Invoice (System)', default='one_time', required=True, tracking=True)

    # --- LOGIC SINKRONISASI UI <-> SYSTEM ---
    @api.depends('invoice_scope')
    def _compute_invoice_mode_ui(self):
        for rec in self:
            # Jika Induk atau Standard, UI mengikuti
            if rec.invoice_scope in ['one_time', 'master']:
                rec.invoice_mode_ui = rec.invoice_scope
            # Jika Anak (Partial), UI tidak relevan (nanti di-hide di XML), default ke one_time
            else:
                rec.invoice_mode_ui = 'one_time'

    def _inverse_invoice_mode_ui(self):
        for rec in self:
            # User hanya boleh ubah jika bukan 'Anak' (Partial Invoice)
            if rec.invoice_scope != 'partial' and rec.invoice_mode_ui:
                rec.invoice_scope = rec.invoice_mode_ui

    # =========================================================

    parent_id = fields.Many2one('master.invoice', string='Master Reference', 
                                domain="[('invoice_scope', '=', 'master')]",
                                readonly=True, index=True)
    
    child_ids = fields.One2many('master.invoice', 'parent_id', string='Daftar Partial Invoice')
    
    # [NEW] Hitung Anak Aktif untuk Smart Button
    child_count = fields.Integer(compute='_compute_child_count', string='Jml Partial')

    def _compute_child_count(self):
        for rec in self:
            # Hanya hitung yang tidak dicancel agar angka di button relevan
            rec.child_count = self.search_count([
                ('parent_id', '=', rec.id),
                ('state', '!=', 'cancel')
            ])

    # === 2. PIHAK TERKAIT (ENTITIES) ===
    partner_id = fields.Many2one('import.partner', string='Importir (Consignee)', 
                                 domain=[('type', '=', 'importir')], 
                                 required=True, tracking=True)
    
    supplier_id = fields.Many2one('import.partner', string='Supplier (Shipper)', 
                                  domain=[('type', '=', 'supplier')], 
                                  required=True, tracking=True)
    
    owner_id = fields.Many2one('import.partner', string='Pemilik Barang', 
                               domain=[('type', '=', 'importir')],
                               help="Diisi jika Importir berbeda dengan Pemilik Barang (PLB)")

    partner_address = fields.Text('Alamat Importir (Snapshot)')
    supplier_address = fields.Text('Alamat Supplier (Snapshot)')

    # === 3. LOGISTIK & PELABUHAN ===
    loading_port_id = fields.Many2one('import.port', string='Pelabuhan Muat')
    transit_port_id = fields.Many2one('import.port', string='Pelabuhan Transit')
    discharge_port_id = fields.Many2one('import.port', string='Pelabuhan Bongkar')
    
    office_id = fields.Many2one('import.office', string='KPPBC Pemasukan')

    # === 4. KEUANGAN (VALUTA & INCOTERMS) ===
    valuta_id = fields.Many2one('import.reference', string='Mata Uang', 
                                domain=[('category', '=', 'valuta')],
                                required=True)
    
    ndpbm = fields.Float('NDPBM (Kurs Pajak)', digits=(12, 4), default=1.0,
                         help="Kurs pajak mingguan untuk perhitungan Bea Masuk")

    incoterm_id = fields.Many2one('import.reference', string='Incoterm', 
                                  domain=[('category', '=', 'incoterm')]) 
    
    # Nilai Transaksi
    fob = fields.Float('Total FOB', compute='_compute_totals', store=True, tracking=True)
    freight = fields.Float('Freight', tracking=True)
    insurance = fields.Float('Insurance', tracking=True)
    other_charges = fields.Float('Biaya Lain (L/C, Bank)')
    
    cif = fields.Float('Total CIF', compute='_compute_totals', store=True, 
                        help="CIF = FOB + Freight + Insurance + Other Charges")

    # === 5. FISIK & KEMASAN ===
    total_bruto = fields.Float('Total Bruto (Kg)', compute='_compute_totals', store=True, readonly=False, tracking=True)
    total_netto = fields.Float('Total Netto (Kg)', compute='_compute_totals', store=True, readonly=False)
    total_volume = fields.Float('Total Volume (m3)', compute='_compute_totals', store=True, readonly=False)
    
    package_qty = fields.Integer('Jumlah Kemasan', compute='_compute_totals', store=True, readonly=False, tracking=True)
    package_type_id = fields.Many2one('import.reference', string='Jenis Kemasan', 
                                      domain=[('category', '=', 'packaging')],
                                      compute='_compute_totals', store=True, readonly=False)

    # === DETAIL BARANG ===
    line_ids = fields.One2many('master.invoice.line', 'invoice_id', string='Detail Barang')
    
    # === RELASI HILIR (VO & LS) ===
    request_id = fields.Many2one('import.request', string='Digunakan di VO', 
                                 readonly=True, copy=False,
                                 help="Link otomatis ke dokumen VO/Planning saat invoice ini dipilih.")

    # [NEW] Relasi ke LS (Cucu)
    ls_ids = fields.One2many('import.request.ls', 'master_invoice_id', string='Laporan Surveyor')
    ls_count = fields.Integer(compute='_compute_ls_count', string='Jumlah LS')

    # === STATUS ===
    state = fields.Selection([
        ('draft', 'Draft'),
        ('posted', 'Posted'),
        ('cancel', 'Cancelled'),
    ], string='Status', default='draft', tracking=True)

    # --- LOGIC METHODS ---

    @api.onchange('partner_id')
    def _onchange_partner(self):
        if self.partner_id:
            self.partner_address = self.partner_id.address or self.partner_id.name

    @api.onchange('supplier_id')
    def _onchange_supplier(self):
        if self.supplier_id:
            self.supplier_address = self.supplier_id.address or self.supplier_id.name

    @api.depends('line_ids.price_subtotal', 'line_ids.netto', 'line_ids.bruto', 'line_ids.volume', 
                 'line_ids.package_qty', 'line_ids.package_type_id',
                 'freight', 'insurance', 'other_charges')
    def _compute_totals(self):
        for rec in self:
            # 1. Hitung Total Uang
            subtotal_fob = sum(rec.line_ids.mapped('price_subtotal'))
            rec.fob = subtotal_fob
            
            # 2. Hitung Total Fisik
            rec.total_netto = sum(rec.line_ids.mapped('netto'))
            rec.total_bruto = sum(rec.line_ids.mapped('bruto'))
            rec.total_volume = sum(rec.line_ids.mapped('volume'))
            rec.package_qty = sum(rec.line_ids.mapped('package_qty'))

            # 3. Logika Jenis Kemasan
            unique_pkg_types = rec.line_ids.mapped('package_type_id')
            if len(unique_pkg_types) == 1:
                rec.package_type_id = unique_pkg_types.id
            elif len(unique_pkg_types) > 1:
                pass 
            else:
                rec.package_type_id = False

            # 4. Hitung CIF
            rec.cif = subtotal_fob + rec.freight + rec.insurance + rec.other_charges

    # [NEW] Compute LS Count
    def _compute_ls_count(self):
        for rec in self:
            rec.ls_count = len(rec.ls_ids)

    # [NEW] Smart Button Action LS
    def action_view_ls(self):
        self.ensure_one()
        return {
            'name': 'Laporan Surveyor (LS)',
            'type': 'ir.actions.act_window',
            'res_model': 'import.request.ls',
            'view_mode': 'tree,form',
            'domain': [('master_invoice_id', '=', self.id)],
            'context': {'default_master_invoice_id': self.id}
        }

    # [NEW] Smart Button Action Partial Invoice (List View Anak)
    def action_view_partial_invoices(self):
        self.ensure_one()
        return {
            'name': 'Partial Invoices',
            'type': 'ir.actions.act_window',
            'res_model': 'master.invoice',
            'view_mode': 'tree,form',
            'domain': [('parent_id', '=', self.id)],
            'context': {
                'default_parent_id': self.id,
                'default_invoice_scope': 'partial' 
            }
        }

    def action_post(self):
        for rec in self:
            if not rec.line_ids:
                raise UserError("Mohon isi detail barang sebelum posting.")
            if not rec.name:
                raise UserError("Nomor Invoice wajib diisi.")
            
            # Validasi Kuota + Snapshot Status
            for line in rec.line_ids:
                if line.quota_detail_id and line.qty_invoice > line.quota_remaining:
                    # [NEW] Jika Partial Mode, validasi ini opsional tergantung kesepakatan
                    # Tapi defaultnya kita strict agar tidak bocor.
                    raise UserError(f"Gagal Post! Barang '{line.product_id.name}' melebihi sisa kuota PI saat ini.")
                
                # Simpan snapshot bahwa kuota aman saat diposting
                line.locked_quota_status = 'ok'

            rec.state = 'posted'

    def action_draft(self):
        # [UPDATE VALIDASI] Cek Tetangga (VO)
        if self.request_id and self.request_id.state not in ['draft', 'revision']:
            raise UserError(f"Gagal Reset! Invoice ini sedang digunakan di VO '{self.request_id.name}' yang berstatus '{self.request_id.state}'.\n\n"
                            "Silakan kembalikan VO ke status Draft terlebih dahulu.")
        
        # [NEW] Validasi Jika sudah punya anak (Partial Invoice) yang aktif
        if self.invoice_scope == 'master' and any(c.state != 'cancel' for c in self.child_ids):
             raise UserError("Tidak bisa reset ke Draft! Master Invoice ini sudah memiliki Partial Invoice yang aktif. Batalkan dulu semua Partial Invoice-nya.")

        self.state = 'draft'

    def action_cancel(self):
        if self.request_id:
            raise UserError(f"Tidak bisa Cancel! Invoice ini sedang digunakan di VO {self.request_id.name}.")
        
        # [NEW] Validasi Anak
        if self.invoice_scope == 'master' and any(c.state != 'cancel' for c in self.child_ids):
             raise UserError("Tidak bisa Cancel! Master Invoice ini memiliki Partial Invoice yang masih aktif.")

        self.state = 'cancel'
        
    def action_view_vo(self):
        self.ensure_one()
        if not self.request_id:
            return
        return {
            'name': 'Import Request (VO)',
            'type': 'ir.actions.act_window',
            'res_model': 'import.request',
            'view_mode': 'form',
            'res_id': self.request_id.id,
        }

    # === [NEW] FITUR UTAMA: GENERATE PARTIAL INVOICE ===
    def action_create_partial_invoice(self):
        self.ensure_one()
        if self.invoice_scope != 'master':
            raise UserError("Fitur ini hanya untuk Invoice bertipe 'Master Contract'.")
        
        if self.state != 'posted':
            raise UserError("Master Invoice harus di-Post terlebih dahulu sebelum membuat Partial Invoice.")

        # 1. Tentukan Nama (Suffix) -> INV-001-01, INV-001-02
        # Hitung semua anak (termasuk cancel) untuk urutan nama agar tidak bentrok
        existing_all_childs = self.with_context(active_test=False).search_count([('parent_id', '=', self.id)])
        next_seq = existing_all_childs + 1
        new_name = f"{self.name}-{str(next_seq).zfill(2)}"

        # 2. Siapkan Detail Barang (Smart Calc Sisa)
        lines_data = []
        for line in self.line_ids:
            # Hitung yang sudah dipake oleh adik-adiknya (Hanya yang AKTIF/Posted/Draft, abaikan Cancel)
            used_qty = 0
            child_lines = self.env['master.invoice.line'].search([
                ('parent_line_id', '=', line.id),
                ('invoice_id.state', '!=', 'cancel') # <--- KUNCI LOGIKA RESET SISA
            ])
            used_qty = sum(child_lines.mapped('qty_invoice'))
            
            remaining_qty = line.qty_invoice - used_qty

            # Hanya buat baris jika masih ada sisa
            if remaining_qty > 0:
                lines_data.append((0, 0, {
                    'product_id': line.product_id.id,
                    'hs_code': line.hs_code,
                    'description': line.description,
                    'country_code_id': line.country_code_id.id,
                    'uom_id': line.uom_id.id,
                    'qty_invoice': remaining_qty, # Otomatis isi Sisa
                    'price_unit': line.price_unit, # Copy Harga Master
                    'netto': 0, # Fisik di-nolkan agar user isi riil
                    'bruto': 0,
                    'volume': 0,
                    'quota_detail_id': line.quota_detail_id.id, # Copy Link Kuota
                    'parent_line_id': line.id, # Link ke Baris Induk
                }))

        if not lines_data:
            raise UserError("Semua barang pada Master Invoice ini sudah habis teralokasi ke Partial Invoice lain!")

        # 3. Create Partial Invoice
        partial_inv = self.create({
            'name': new_name,
            'doc_date': fields.Date.context_today(self),
            'doc_type_id': self.doc_type_id.id,
            'invoice_scope': 'partial', # SET SEBAGAI ANAK (SYSTEM LOGIC)
            'parent_id': self.id,       # LINK KE BAPAK
            'partner_id': self.partner_id.id,
            'supplier_id': self.supplier_id.id,
            'owner_id': self.owner_id.id,
            'valuta_id': self.valuta_id.id,
            'incoterm_id': self.incoterm_id.id,
            'loading_port_id': self.loading_port_id.id,
            'transit_port_id': self.transit_port_id.id,
            'discharge_port_id': self.discharge_port_id.id,
            'office_id': self.office_id.id,
            'line_ids': lines_data,
        })

        # 4. Redirect ke Form Baru
        return {
            'name': f'Partial Invoice ({new_name})',
            'type': 'ir.actions.act_window',
            'res_model': 'master.invoice',
            'view_mode': 'form',
            'res_id': partial_inv.id,
            'target': 'current',
        }


class MasterInvoiceLine(models.Model):
    _name = 'master.invoice.line'
    _description = 'Detail Master Invoice'

    invoice_id = fields.Many2one('master.invoice', string='Header Invoice', ondelete='cascade')
    
    # [NEW] Link ke Baris Induk (Untuk Partial Mode)
    parent_line_id = fields.Many2one('master.invoice.line', string='Ref Baris Master', index=True)

    # === BARANG ===
    product_id = fields.Many2one('import.product', string='Uraian Barang', required=True)
    hs_code = fields.Char('HS Code')
    description = fields.Char('Uraian Barang (Invoice)')
    
    country_code_id = fields.Many2one('import.reference', string='Negara Asal', domain=[('category', '=', 'country_code')], 
                                      help="ID untuk Indonesia, CN untuk China, dll.")
    
    # === STRATEGI KUOTA (VIA POP-UP SEARCH) ===
    quota_detail_id = fields.Many2one('import.quota.detail', string='ID Kuota', readonly=True)
    quota_header_name = fields.Char(related='quota_detail_id.quota_name', string='Gunakan PI', readonly=True)
    
    # Sisa Saldo (Realtime)
    quota_remaining = fields.Float(related='quota_detail_id.remaining_quota', string='Sisa Saldo PI', readonly=True)

    # === LOGIC SNAPSHOT / AUDIT TRAIL ===
    # 1. Field Penyimpan Status (Database)
    locked_quota_status = fields.Selection([
        ('ok', 'Aman'),
        ('over', 'Over Quota')
    ], string='Status Terkunci', copy=False)

    # 2. Field Penentu Tampilan (Computed Hybrid)
    quota_visual_status = fields.Selection([
        ('ok', 'Aman'),
        ('over', 'Over Quota')
    ], compute='_compute_quota_visual', string='Status Kuota')

    @api.depends('invoice_id.state', 'quota_detail_id', 'qty_invoice', 'quota_remaining', 'locked_quota_status')
    def _compute_quota_visual(self):
        for line in self:
            # Jika Dokumen sudah Posted -> Pake Data Lama (Snapshot)
            if line.invoice_id.state == 'posted':
                line.quota_visual_status = line.locked_quota_status or 'ok'
            
            # Jika Dokumen masih Draft -> Pake Data Live
            else:
                if line.quota_detail_id and line.qty_invoice > line.quota_remaining:
                    line.quota_visual_status = 'over'
                else:
                    line.quota_visual_status = 'ok'

    # === QTY & HARGA ===
    qty_invoice = fields.Float('Qty', required=True, default=1.0)
    uom_id = fields.Many2one('import.reference', string='Satuan', 
                             domain=[('category', '=', 'uom')], required=True)
    
    price_unit = fields.Float('Harga Satuan', required=True, digits=(12, 4))
    price_subtotal = fields.Float('Subtotal (FOB)', compute='_compute_subtotal', store=True)

    # === FISIK PER BARIS ===
    netto = fields.Float('Netto (Kg)')
    bruto = fields.Float('Bruto (Kg)')
    volume = fields.Float('Volume (m3)')

    # === KEMASAN PER BARIS ===
    package_qty = fields.Integer('Jml Kemasan')
    package_type_id = fields.Many2one('import.reference', string='Jenis Kemasan', 
                                      domain=[('category', '=', 'packaging')])

    @api.depends('qty_invoice', 'price_unit')
    def _compute_subtotal(self):
        for line in self:
            line.price_subtotal = line.qty_invoice * line.price_unit

    @api.onchange('product_id')
    def _onchange_product(self):
        if self.product_id:
            self.hs_code = self.product_id.hs_code
            self.description = self.product_id.name
            self.uom_id = self.product_id.uom_id
            
            if hasattr(self.product_id, 'country_code_id') and self.product_id.country_code_id:
                self.country_code_id = self.product_id.country_code_id
            
            self.quota_detail_id = False
            return self._onchange_hs_code()

    @api.onchange('hs_code')
    def _onchange_hs_code(self):
        domain = {}
        
        # A. Filter Produk
        if self.hs_code:
            domain['product_id'] = [('hs_code', '=', self.hs_code)]
        else:
            domain['product_id'] = []

        # B. Filter Kuota
        quota_data = self._get_quota_domain()
        if quota_data and 'domain' in quota_data:
            domain.update(quota_data['domain'])

        return {'domain': domain}

    def _get_quota_domain(self):
        domain = [
            ('hs_code', '=', self.hs_code), 
            ('remaining_quota', '>', 0),
            ('quota_id.is_active_quota', '=', True)
        ]
        
        if self.invoice_id.partner_id:
            domain.append(('quota_id.partner_id', '=', self.invoice_id.partner_id.id))
            
        return {'domain': {'quota_detail_id': domain}}

    def action_search_quota(self):
        self.ensure_one()
        domain_data = self._get_quota_domain()
        domain = domain_data['domain']['quota_detail_id']
        
        view_id = self.env.ref('custom_import_planning.view_import_quota_popup_tree').id
        
        return {
            'name': f'Pilih Kuota (HS: {self.hs_code or "?"})',
            'type': 'ir.actions.act_window',
            'res_model': 'import.quota.detail', 
            'view_mode': 'tree',
            'views': [(view_id, 'tree')],
            'target': 'new',
            'domain': domain,
            'context': {
                'active_line_id': self.id,       
                'active_model': 'master.invoice.line',
                'default_line_id': self.id
            } 
        }

    @api.onchange('quota_detail_id')
    def _onchange_quota_reverse_fill(self):
        if self.quota_detail_id:
            if not self.invoice_id.partner_id:
                self.invoice_id.partner_id = self.quota_detail_id.quota_id.partner_id
                self.invoice_id._onchange_partner()
            elif self.invoice_id.partner_id != self.quota_detail_id.quota_id.partner_id:
                self.quota_detail_id = False
                return {
                    'warning': {
                        'title': "Akses Ditolak",
                        'message': "Kuota yang Anda pilih bukan milik Importir di Header Invoice ini!"
                    }
                }
            self._check_balance_warning()

    @api.onchange('qty_invoice')
    def _check_balance_warning(self):
        # 1. Cek Kuota (Logic Lama)
        if self.quota_detail_id and self.qty_invoice > self.quota_detail_id.remaining_quota:
            return {
                'warning': {
                    'title': "Kuota Tidak Cukup",
                    'message': f"PERINGATAN: Qty Invoice ({self.qty_invoice}) melebihi sisa saldo Kuota ({self.quota_detail_id.remaining_quota})!"
                }
            }
        
    # [NEW] VALIDASI HARDCORE: Mencegah Partial Invoice melebihi Induk
    @api.constrains('qty_invoice', 'parent_line_id')
    def _check_master_qty_limit(self):
        for line in self:
            # Hanya jalankan jika ini adalah Partial Invoice (Punya Bapak)
            if line.invoice_id.invoice_scope == 'partial' and line.parent_line_id:
                master_qty = line.parent_line_id.qty_invoice
                
                # Cari saudara-saudaranya (termasuk diri sendiri)
                siblings = self.search([
                    ('parent_line_id', '=', line.parent_line_id.id),
                    ('invoice_id.state', '!=', 'cancel'),
                    ('id', '!=', line.id) # Exclude current record in DB (for updated value check)
                ])
                
                used_by_siblings = sum(siblings.mapped('qty_invoice'))
                total_proposed = used_by_siblings + line.qty_invoice
                
                if total_proposed > master_qty:
                    remaining = master_qty - used_by_siblings
                    raise ValidationError(
                        f"OVER LIMIT! Barang '{line.product_id.name}' melebihi kontrak Master Invoice.\n"
                        f"Total Master: {master_qty}\n"
                        f"Sudah Dipakai: {used_by_siblings}\n"
                        f"Sisa Tersedia: {remaining}\n"
                        f"Yang Anda Input: {line.qty_invoice}"
                    )